# BIP39 Tool

Convert BIP39 mnemonic phrases to addresses and private keys, keep notes for
your addresses, and check their balances.

This is a fork of [iancoleman/bip39](https://github.com/iancoleman/bip39). The
page works offline, like the original. Notes stay on your own computer. A
separate tool checks the balances online and never needs your mnemonic.

## What this fork adds

* **Address notes** - Write a note next to any derived address, such as
  "savings" or "donations". Notes are saved while you type, and are back the
  next time you enter the same mnemonic. They are plain text files on your own
  computer.
* **Addresses with Notes** - A list of all addresses that have a note, grouped
  by coin, as a table or CSV. The table also shows the public and private keys
  and has copy buttons.
* **Balances** - `balances.py` shows the balance and value of every address with
  a note, including tokens, and the total. It needs no mnemonic or key.
* **Bug fix** - BCH, SLP, HNS and TRX now work correctly if another coin, such
  as DOGE, was selected before.

Everything else works as in the original. More details are in [FORK.md](FORK.md).

### Using address notes

You need Python 3, and no other packages. Start the local server in the folder
of this repository, then open http://127.0.0.1:8000

```
$ python notes_server.py
```

Enter a mnemonic and write in the Note column of the Derived Addresses table.
Notes are kept in the folder `notes`. To use another folder, create it first:

```
$ python notes_server.py --notes-dir "/path/to/my-notes"
```

The mnemonic and the private keys are never saved and never sent to the server.

### Showing balances

```
$ python balances.py --notes-dir "/path/to/my-notes" --currency usd
```

* Coins: BTC, LTC, DOGE, BCH, TRX, ETH, BSC, Arbitrum, Base, Optimism, Polygon
  and Avalanche.
* `--testnets` also lists the coins on test networks, which have no value.
* `--html` also saves the report as a web page and opens it. Every report is
  kept in the folder `reports`, next to your notes.
* `--coin BTC,ETH` checks only these coins.

### Before you use it with real funds

* Enter a real mnemonic only on a computer that is offline. Address notes work
  offline too.
* Notes are not encrypted. Anyone who can read the files learns which addresses
  are yours.
* `balances.py` sends your addresses to public services, which can tell that
  they belong together.

## Online Version

https://iancoleman.io/bip39/

The online version and the releases below are those of the original project. They
do not have the additions of this fork.

## Standalone offline version

Download `bip39-standalone.html` from
[the releases](https://github.com/iancoleman/bip39/releases).

Open the file in a browser by double clicking it.

This can be compiled from source using the command `python compile.py`

## Usage

Enter your BIP39 phrase into the 'BIP39 Phrase' field, or press
'Generate Random Phrase'

If required, set the derivation path, although the defaults are quite usable.

See the table for a list of addresses generated from the phrase.

Toggle columns to blank to easily copy/paste a single column of data, eg to
import private keys into a wallet or supply someone with a list of addresses.

The BIP32 keys can be used at [bip32.org](https://bip32.org) if desired.

## Contributors

* [Ian Coleman](https://github.com/iancoleman) - author of the original tool
* [Rojar Smith](https://github.com/rojarsmith) - author of this fork
* [Everyone who contributed to the original tool](https://github.com/iancoleman/bip39/graphs/contributors)

## Donations

### This fork

If the additions of this fork are useful to you, you can support Rojar Smith.
Scan a code with your phone or wallet app, or copy the address:

| BTC | ETH |
|---|---|
| <img src="images/donate-btc.png" alt="QR code to send BTC" width="160"> | <img src="images/donate-eth.png" alt="QR code to send ETH" width="160"> |
| `1Nnhd6SEqHcTwJupSSCo4oPj9wcZSTMW28` | `0xAF5e6b4a618238A9Bf202a78087f6F06351117e1` |

You can also use PayPal: [paypal.me/rojarsmith](https://paypal.me/rojarsmith)

### The original project

Since this project is the efforts of many people, most of which don't appear in
the obvious places like code or issues, donating to the project itself causes
significant operational difficulties.

As a result, if you would like to support this project financially you are
encouraged to donate to one of the many groups that makes the internet a place
amenable to projects such as this one.

[Donation-accepting organizations and projects](https://en.bitcoin.it/wiki/Donation-accepting_organizations_and_projects)

If the list is too difficult to choose from, the EFF is a good choice.

[Electronic Frontier Foundation](https://supporters.eff.org/donate)

or for a direct bitcoin address, consider donating to the
[Free Software Foundation](https://www.fsf.org/about/ways-to-donate/)
at 1PC9aZC4hNX2rmmrt7uHTfYAS3hRbph4UN

![alt text](https://static.fsf.org/nosvn/images/bitcoin_qrcodes/fsf.png "FSF Bitcoin Address")

## Making changes

Please do not make modifications to `bip39-standalone.html`, since they will
be overwritten by `compile.py`.

Make changes in `src/*`.

Changes are applied during release using the command `python compile.py`, so
please do not commit changes to `bip39-standalone.html`

# Tests

Tests depend on

* nodejs
* selenium webdriver - cd /path/to/bip39/tests; npm install
* selenium driver for firefox ([geckodriver](https://github.com/mozilla/geckodriver/releases)) and / or chrome ([chromedriver](https://sites.google.com/a/chromium.org/chromedriver/downloads))
* jasmine - npm install --global jasmine

Before running tests, the site must be served at http://localhost:8000.

```
$ cd /path/to/bip39/src
$ python -m http.server

or for python2
$ python -m SimpleHTTPServer
```

Run tests from the command-line

```
$ cd /path/to/bip39/tests
$ jasmine spec/tests.js
```

# License

This BIP39 tool is released under the terms of the MIT license. See LICENSE for
more information or see https://opensource.org/licenses/MIT.
