// Notes for derived addresses, kept in plain text files by notes_server.py.
// See "Address notes" in FORK.md.

var addressNotes = (function() {

    var API = "/api/notes";
    var SAVE_DELAY = 600;
    var RETRY_DELAY = 5000;

    var DOM = {};
    var onLoad = null;
    var rootKey = null;
    var walletId = null;
    var notes = null;       // Notes of the current wallet, null until loaded
    var isLoading = false;
    var loadNumber = 0;     // Identifies the latest load, so older ones are ignored
    var unsaved = {};       // Changes the server has not confirmed yet
    var saveTimer = null;
    var requests = Promise.resolve();

    function init(loadedCallback) {
        onLoad = loadedCallback;
        DOM.body = $("body");
        DOM.checkbox = $(".load-notes");
        DOM.status = $(".load-notes-status");
        DOM.rows = $(".addresses");
        DOM.checkbox.on("change", load);
        $(window).on("pagehide", save);
        $(window).on("beforeunload", function(e) {
            save();
            var hasFailed = Object.keys(unsaved).some(function(id) {
                return unsaved[id].hasFailed;
            });
            if (hasFailed) {
                e.preventDefault();
                return "Some notes are not saved";
            }
        });
        load();
    }

    // Call when the root key may have changed, before rows are added, and with
    // null when the wallet is cleared
    function setWallet(newRootKey) {
        rootKey = newRootKey;
        var isReady = notes !== null || isLoading;
        if (getWalletId() !== walletId || !isReady) {
            load();
        }
    }

    function load() {
        save();
        notes = null;
        isLoading = false;
        walletId = getWalletId();
        DOM.body.removeClass("notes-loaded");
        addressNotesList.clear();
        var thisLoad = ++loadNumber;
        if (!DOM.checkbox.prop("checked")) {
            setStatus("");
            return;
        }
        if (!isLocalServer()) {
            setStatus("Not connected. Run notes_server.py to use notes.");
            return;
        }
        isLoading = true;
        var url = walletId === null ? API : API + "/" + walletId;
        send("GET", url).then(function(answer) {
            if (thisLoad !== loadNumber) {
                return;
            }
            isLoading = false;
            if (walletId === null) {
                setStatus(rootKey ? "Notes need a private root key." : "Connected.");
                return;
            }
            notes = {};
            answer.notes.forEach(function(item) {
                notes[getKey(item.path, item.address)] = item.note;
            });
            Object.keys(unsaved).forEach(function(id) {
                var change = unsaved[id];
                if (change.walletId === walletId) {
                    notes[getKey(change.path, change.address)] = change.note;
                }
            });
            DOM.rows.find("tr").each(function() {
                showNote($(this));
            });
            updateList();
            addressNotesList.showFiles(answer.files);
            DOM.body.addClass("notes-loaded");
            setStatus(answer.notes.length + " loaded from address-notes-" + walletId + ".txt");
            if (DOM.rows.find("tr").length > 0) {
                onLoad();
            }
        }).catch(function(error) {
            if (thisLoad === loadNumber) {
                isLoading = false;
                setStatus("Not loaded. " + error.message);
            }
        });
    }

    // The id is a one-way hash of the root key itself, not of its text, so it
    // is the same for every coin and does not reveal the key.
    function getWalletId() {
        if (!rootKey || rootKey.isNeutered()) {
            return null;
        }
        var hex = rootKey.keyPair.d.toBuffer(32).toString("hex") + rootKey.chainCode.toString("hex");
        var hmac = new sjcl.misc.hmac(sjcl.codec.hex.toBits(hex), sjcl.hash.sha256);
        return sjcl.codec.hex.fromBits(hmac.encrypt("bip39-wllet/address-notes/v1")).slice(0, 16);
    }

    // Never send wallet ids and addresses to a server on another computer
    function isLocalServer() {
        return location.protocol === "http:" &&
            (location.hostname === "localhost" || location.hostname === "127.0.0.1");
    }

    // The address is part of the key because settings such as BIP38 give the
    // same path a different address.
    function getKey(path, address) {
        return path + "\t" + address;
    }

    function addRow(row, path, address) {
        row.data("path", path);
        row.data("address", address);
        row.find(".note input")
            .attr("aria-label", "Note for " + path)
            .on("input", noteChanged)
            .on("change", save);
        showNote(row);
    }

    function getNote(row) {
        var key = getKey(row.data("path"), row.data("address"));
        return notes !== null && notes.hasOwnProperty(key) ? notes[key] : "";
    }

    function showNote(row) {
        row.find(".note input").val(getNote(row));
        highlightRow(row);
    }

    function highlightRow(row) {
        row.toggleClass("has-note", !isBlank(getNote(row)));
    }

    // A note of only spaces is not stored, so it does not count
    function isBlank(note) {
        return $.trim(note) === "";
    }

    function updateList() {
        var keys = Object.keys(notes).filter(function(key) {
            return !isBlank(notes[key]);
        });
        addressNotesList.show(keys.map(function(key) {
            var parts = key.split("\t");
            return { path: parts[0], address: parts[1], note: notes[key] };
        }));
    }

    function noteChanged() {
        var row = $(this).closest("tr");
        var change = {
            walletId: walletId,
            path: row.data("path"),
            address: row.data("address"),
            note: $(this).val(),
        };
        var key = getKey(change.path, change.address);
        notes[key] = change.note;
        highlightRow(row);
        updateList();
        unsaved[walletId + "\t" + key] = change;
        saveIn(SAVE_DELAY);
    }

    function saveIn(delay) {
        clearTimeout(saveTimer);
        saveTimer = setTimeout(save, delay);
    }

    function save() {
        clearTimeout(saveTimer);
        Object.keys(unsaved).forEach(function(id) {
            var change = unsaved[id];
            if (change.sending) {
                return;
            }
            change.sending = true;
            send("PUT", API + "/" + change.walletId, {
                path: change.path,
                address: change.address,
                note: change.note,
            }).then(function(answer) {
                // The first note of a wallet creates its file
                if (change.walletId === walletId) {
                    addressNotesList.showFiles(answer.files);
                }
                // If the note was edited again meanwhile, that change is next
                if (unsaved[id] === change) {
                    delete unsaved[id];
                    markRow(change, null);
                }
            }).catch(function(error) {
                change.sending = false;
                change.hasFailed = true;
                markRow(change, "Not saved. " + error.message);
                saveIn(RETRY_DELAY);
            });
        });
    }

    function markRow(change, problem) {
        if (change.walletId !== walletId) {
            return;
        }
        DOM.rows.find("tr").each(function() {
            var row = $(this);
            if (row.data("path") === change.path && row.data("address") === change.address) {
                row.find(".note").toggleClass("note-unsaved", problem !== null)
                    .attr("title", problem || "");
            }
        });
        setStatus(problem || "Saved to address-notes-" + walletId + ".txt");
    }

    // Requests run one at a time, so a load always includes earlier saves
    function send(method, url, data) {
        var request = requests.then(function() {
            return fetch(url, {
                method: method,
                headers: { "X-Address-Notes": "1" },
                body: data && JSON.stringify(data),
                keepalive: true,
            });
        }).catch(function() {
            throw new Error("Cannot reach notes_server.py. Is it running?");
        }).then(function(response) {
            return response.json().catch(function() {
                throw new Error("This page was not opened from notes_server.py.");
            }).then(function(answer) {
                if (!response.ok) {
                    throw new Error(answer.error);
                }
                return answer;
            });
        });
        requests = request.catch(function() {});
        return request;
    }

    function setStatus(text) {
        DOM.status.text(text);
    }

    function csvHeading() {
        return notes === null ? "" : ",note";
    }

    function csvField(row) {
        return notes === null ? "" : "," + addressNotesList.quoteCsv(getNote(row));
    }

    return {
        init: init,
        setWallet: setWallet,
        addRow: addRow,
        csvHeading: csvHeading,
        csvField: csvField,
    };

})();
