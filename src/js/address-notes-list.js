// Read-only list of all notes of the current wallet, grouped by coin.
// address-notes.js calls show() whenever the notes change.

var addressNotesList = (function() {

    // Paths of these purposes have the coin number in second place
    var COIN_PATH = /^m\/(?:44|48|49|84|86)'\/(\d+)'/;
    var NO_COIN = Infinity;     // Sorts after every coin number
    var TESTNET = 1;

    var DOM = {};
    var coinNames = {};         // Coin number to the names that use it
    var setQrEvents = null;

    function init(networks, qrEventsSetter) {
        setQrEvents = qrEventsSetter;
        DOM.sections = $(".notes-list-sections");
        DOM.csv = $(".notes-list-csv");
        DOM.template = $("#notes-list-section-template");
        // index.js has each coin number only inside the coin's onSelect
        networks.forEach(function(network) {
            var match = /setHdCoin\((\w+)\)/.exec(network.onSelect.toString());
            if (match) {
                var coin = Number(match[1]);
                coinNames[coin] = (coinNames[coin] || []).concat(network.name);
            }
        });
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
        showTables(items);
        showCsv(items);
    }

    function showTables(items) {
        // Close an open QR code, since its address is about to be replaced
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
            var address = $("<span data-show-qr>").text(item.address);
            setQrEvents(address);
            rows.append($("<tr>").append(
                $("<td>").text(item.note),
                $("<td>").text(item.path),
                $("<td>").append(address)
            ));
        });
    }

    function showCsv(items) {
        var lines = items.map(function(item) {
            var coin = getNames(item.coin).join(" / ");
            return [coin, item.path, item.address, item.note].map(quoteCsv).join(",") + "\n";
        });
        DOM.csv.val("coin,path,address,note\n" + lines.join(""));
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
        // Shortest first puts a coin before its testnet or legacy version
        return (coinNames[coin] || ["Coin " + coin]).slice().sort(function(a, b) {
            return a.length - b.length;
        });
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
        show: show,
        quoteCsv: quoteCsv,
    };

})();
