// Read-only list of all notes of the current wallet, grouped by coin.
// address-notes.js calls show() whenever the notes change.

var addressNotesList = (function() {

    // Paths of these purposes have the coin number in second place
    var COIN_PATH = /^m\/(?:44|48|49|84|86)'\/(\d+)'/;
    var NO_COIN = Infinity;     // Sorts after every coin number
    var TESTNET = 1;
    var NO_KEYS = {};           // Searched for, but not found
    var FILE_USES = { notes: "Notes of this wallet", backup: "Latest backup" };

    var DOM = {};
    var networks = [];
    var coinNetworks = {};      // Coin number to the networks that use it
    var setQrEvents = null;
    var findKeys = null;

    // Keys are only kept here while the wallet is open. They are never sent to
    // notes_server.py and are not in the CSV.
    var foundKeys = {};
    var searches = [];
    var searchTimer = null;

    // findKeys(networkIndexes, path, address) gives the keys, or null if none of
    // the networks has this address at the path
    function init(allNetworks, qrEventsSetter, keyFinder) {
        networks = allNetworks;
        setQrEvents = qrEventsSetter;
        findKeys = keyFinder;
        DOM.block = $(".notes-list");
        DOM.sections = $(".notes-list-sections");
        DOM.csv = $(".notes-list-csv");
        DOM.files = $(".notes-list-files");
        DOM.network = $(".network");
        DOM.template = $("#notes-list-section-template");
        // index.js has each coin number only inside the coin's onSelect
        networks.forEach(function(network, i) {
            var match = /setHdCoin\((\w+)\)/.exec(network.onSelect.toString());
            if (match) {
                var coin = Number(match[1]);
                coinNetworks[coin] = (coinNetworks[coin] || []).concat(i);
            }
        });
        // Shortest name first puts a coin before its testnet or legacy version
        Object.keys(coinNetworks).forEach(function(coin) {
            coinNetworks[coin].sort(function(a, b) {
                return networks[a].name.length - networks[b].name.length;
            });
        });
        DOM.sections.on("click", ".notes-list-toggle", function() {
            DOM.block.toggleClass("notes-list-hide-" + $(this).data("column"));
        });
        DOM.sections.on("click", ".notes-list-copy", copy);
    }

    // Call when another wallet is entered
    function clear() {
        foundKeys = {};
        show([]);
    }

    // Each item has a path, an address and a note
    function show(items) {
        items = items.map(function(item) {
            return {
                coin: getCoin(item.path),
                path: item.path,
                address: item.address,
                note: item.note,
            };
        }).sort(compareItems);
        clearTimeout(searchTimer);
        searches = [];
        showTables(items);
        showCsv(items);
        searchNext();
    }

    function showTables(items) {
        // Close an open QR code, since its text is about to be replaced
        DOM.sections.find("[data-show-qr]:hover").trigger("mouseleave");
        DOM.sections.empty();
        if (items.length === 0) {
            DOM.sections.append($("<p>").text("No notes yet."));
        }
        var rows = null;
        items.forEach(function(item, i) {
            if (i === 0 || item.coin !== items[i - 1].coin) {
                var section = $(DOM.template.html());
                var names = getNames(item.coin);
                section.find(".notes-list-coin").text(names[0]);
                section.find(".notes-list-shared").text(names.slice(1).map(function(name) {
                    return "/ " + name;
                }).join(" "));
                rows = section.find("tbody");
                DOM.sections.append(section);
            }
            var row = $("<tr>").append(["note", "path", "address", "pubkey", "privkey"].map(function(column) {
                return $("<td>").addClass("notes-list-" + column);
            }));
            fillCell(row, "note", item.note);
            fillCell(row, "path", item.path);
            fillCell(row, "address", item.address, true);
            showKeys(row, item);
            rows.append(row);
        });
    }

    function fillCell(row, column, text, hasQr) {
        var cell = $("<div>").append($("<span>").text(text));
        if (text !== "") {
            cell.append($('<button type="button" class="notes-list-copy btn btn-default btn-xs">Copy</button>'));
        }
        if (hasQr) {
            setQrEvents(cell.find("span").attr("data-show-qr", ""));
        }
        row.find(".notes-list-" + column).empty().append(cell);
    }

    function showKeys(row, item) {
        var keys = foundKeys[item.path + "\t" + item.address];
        if (keys && keys !== NO_KEYS) {
            fillCell(row, "pubkey", keys.pubkey, true);
            fillCell(row, "privkey", keys.privkey, true);
            return;
        }
        row.find(".notes-list-pubkey, .notes-list-privkey")
            .text(keys ? "Not available" : "Calculating...")
            .attr("title", keys ? "This path does not give this address, for example because BIP38 was on" : "");
        if (!keys) {
            searches.push({ row: row, item: item });
        }
    }

    // One note at a time, so the page stays responsive
    function searchNext() {
        if (searches.length === 0) {
            return;
        }
        searchTimer = setTimeout(function() {
            var search = searches.shift();
            var item = search.item;
            var keys = findKeys(getNetworks(item.coin), item.path, item.address);
            foundKeys[item.path + "\t" + item.address] = keys || NO_KEYS;
            showKeys(search.row, item);
            searchNext();
        }, 0);
    }

    // The networks an address can belong to, most likely first. The path's own
    // coin comes first, because another coin can have the same address with a
    // different private key format.
    function getNetworks(coin) {
        var selected = Number(DOM.network.val());
        if (coinNetworks[coin]) {
            return coinNetworks[coin].concat(selected);
        }
        return [selected, coinNetworks[0][0]].concat(Object.keys(networks).map(Number));
    }

    function copy() {
        var button = $(this);
        var text = button.closest("td").find("span").text();
        var copied = navigator.clipboard ? navigator.clipboard.writeText(text) : Promise.reject();
        copied.then(function() {
            return "Copied";
        }, function() {
            return "Failed";
        }).then(function(result) {
            button.text(result);
            setTimeout(function() {
                button.text("Copy");
            }, 1500);
        });
    }

    function showCsv(items) {
        var lines = items.map(function(item) {
            var coin = getNames(item.coin).join(" / ");
            return [coin, item.path, item.address, item.note].map(quoteCsv).join(",") + "\n";
        });
        DOM.csv.val("coin,path,address,note\n" + lines.join(""));
    }

    // Each file has a use and a name. There are none before the first note, and
    // no list at all if notes_server.py was started before an update.
    function showFiles(files) {
        var lines = (files || []).map(function(file) {
            return $("<li>").text(FILE_USES[file.use] + ": ").append($("<code>").text(file.name));
        });
        if (lines.length === 0) {
            var reason = files ? "None yet. The first note creates one." : "Restart notes_server.py to see them.";
            lines.push($("<li>").text(reason));
        }
        DOM.files.empty().append(lines);
    }

    function getCoin(path) {
        var match = COIN_PATH.exec(path);
        return match ? Number(match[1]) : NO_COIN;
    }

    // Several names if the coins share a number, as the path cannot tell which
    function getNames(coin) {
        if (coin === NO_COIN) {
            return ["Other paths (no coin number)"];
        }
        if (coin === TESTNET) {
            return ["Testnet (all coins)"];
        }
        return coinNetworks[coin] ? coinNetworks[coin].map(function(i) {
            return networks[i].name;
        }) : ["Coin " + coin];
    }

    // Same order as the file: number by number, so index 2 is before index 10
    function compareItems(a, b) {
        if (a.coin !== b.coin) {
            return a.coin < b.coin ? -1 : 1;
        }
        var x = a.path.split("/");
        var y = b.path.split("/");
        for (var i = 1; i < x.length && i < y.length; i++) {
            var difference = parseInt(x[i]) - parseInt(y[i]) || x[i].length - y[i].length;
            if (difference !== 0) {
                return difference;
            }
        }
        if (x.length !== y.length) {
            return x.length - y.length;
        }
        return a.address < b.address ? -1 : 1;
    }

    function quoteCsv(text) {
        return /[",\r\n]/.test(text) ? '"' + text.replace(/"/g, '""') + '"' : text;
    }

    return {
        init: init,
        clear: clear,
        show: show,
        showFiles: showFiles,
        quoteCsv: quoteCsv,
    };

})();
