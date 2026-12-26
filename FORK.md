# Fork maintenance

This repo is a fork of [iancoleman/bip39](https://github.com/iancoleman/bip39), branched at `de71c22` (v0.5.6).

As of 2026-12-24, upstream last merged a PR on 2023-08-01 and has 53 open PRs. The fork should stay easy to sync and able to send clean PRs, but its features must not depend on upstream accepting them.

## First-time setup

These settings live only in the local `.git/config`, so repeat them after every fresh clone:

```powershell
git remote add upstream https://github.com/iancoleman/bip39.git
git remote set-url --push upstream DISABLED
gh repo set-default rojarsmith/bip39-wllet
git branch --track master origin/master
```

- `DISABLED` is a deliberately invalid URL that prevents accidental pushes to upstream.
- `gh repo set-default` stops `gh pr create` from opening PRs against upstream.

## Branches

| Branch | Purpose |
|---|---|
| `master` | Mirror of upstream; never commit to it directly |
| `wallet` | Main development branch of this fork |
| Upstream PR branches | Created from `upstream/master`; one change per PR |
| `fix-sticky-network` | An upstream PR branch, not sent as of 2026-12-26. It fixes BCH, SLP, HNS and TRX using the network of the coin selected before them. `wallet` already has this fix, so delete the branch once the PR is merged or if it will not be sent |

`FORK.md` and `CLAUDE.md` belong only on `wallet`. Keep them out of `master` and upstream PRs.

## Syncing with upstream

```powershell
git fetch --no-tags upstream
git switch master
git merge --ff-only upstream/master
git push origin master
git switch wallet
git merge master
```

- Merge, do not squash. Squashing drops the common ancestor, so the same conflicts keep coming back.
- If `--ff-only` fails, `master` contains a commit it should not have. Find out why before doing anything else, and do not force it.
- If GitHub's "Sync fork" offers "Discard commits", do not click it.

## Sending a PR to upstream

```powershell
git fetch --no-tags upstream
git switch -c fix-something --no-track upstream/master
git push -u origin fix-something
gh pr create --repo iancoleman/bip39
```

## Changing the code

- `src/js/index.js`, `src/index.html`, `tests/spec/tests.js` and `changelog.md` are the most likely to conflict. Keep changes to them as small as possible.
- Put new features in new files, like the existing `src/js/*-util.js`, and add only a few lines of calls to the files above.
- New tags must match `<script src="..."></script>` or `<link rel="stylesheet" href="...">` exactly. Otherwise `compile.py` will not bundle them into the standalone file.
- Do not reformat whole files or refactor along the way. Keep 4-space indentation and LF line endings.
- Do not commit `bip39-standalone.html`; it is a build output.
- Keep the original copyright notice in `LICENSE`.

### Third-party libraries

`src/js/bip39-libs.js` is a generated single-line file. Do not edit it or resolve conflicts in it by hand. To update it, change `libs/combined`, rebuild it as described in that directory's `readme.md`, and commit the result separately.

Some dependencies use `git://github.com`, a protocol GitHub no longer supports. Before rebuilding, switch to HTTPS in the same PowerShell window:

```powershell
$env:GIT_CONFIG_COUNT = '1'
$env:GIT_CONFIG_KEY_0 = 'url.https://github.com/.insteadOf'
$env:GIT_CONFIG_VALUE_0 = 'git://github.com/'
```

The repositories are reachable over HTTPS, but the full rebuild has not been tested yet.

## Running and testing

Start the local server and open `http://127.0.0.1:8000`. It serves `src` and stores address notes:

```powershell
python notes_server.py
```

Build the standalone offline file, `bip39-standalone.html`:

```powershell
python compile.py
```

Test the notes server and the balance tool. Neither test sends anything to the internet:

```powershell
python tests/test_notes_server.py
python tests/test_balances.py
```

The page tests in `tests/spec/tests.js` use Selenium; see `readme.md` for what to install. Chrome, the default, reads the local file directly. Firefox needs the server above to be running first.

## Address notes

With "Load note database" on, the Derived Addresses table has a Note column. Notes load when a wallet is entered and save while typing.

- `notes_server.py` stores the notes, because a web page cannot open files by itself. Without it, including in the standalone file, the Note column and the list below are hidden and everything else works as usual.
- Notes are kept in `notes`. To use another folder, create it and give it at every start: `python notes_server.py --notes-dir "D:\my-notes"`. A small script outside this repo saves typing it and keeps the path private.
- If that folder cannot be found, for example because its drive is not connected, the server reports it instead of showing an empty wallet or creating the folder.
- Each wallet has its own file, `address-notes-<id>.txt`. The id is a one-way hash of the root key, so a different passphrase means a different file. Changing how the id is calculated would disconnect existing files.
- Each line is a path, an address and a note, separated by tabs. Only addresses with a note are listed, sorted by the numbers in the path.
- A note is shown only if both path and address match, because options such as BIP38 change the address of a path.
- EOS and FIO have account names instead of addresses, so their address is blank and only the path has to match.
- Opening a wallet first copies its file to `backups` in the same folder if it changed since the last copy. The latest 30 copies of each file are kept. To restore one, copy it over the original file.
- If a file has a line the server cannot read, it reports the line number and leaves the file unchanged.
- "Addresses with Notes", below Derived Addresses, is a read-only list of all notes of the wallet, grouped by coin, as a table or CSV.
- "Files used", below that list, shows the full path of the wallet's note file and of its latest backup.
- The table also shows the public and private key of each address. They are calculated in the page, never sent to `notes_server.py`, and are not in the note files or the CSV. A key is shown only if its path gives exactly the noted address, so notes made with BIP38 on show "Not available".
- `findKeys` in `src/js/index.js` gets these keys by running the row calculation of Derived Addresses for the note's coin. A coin added by upstream works without extra code. If the calculation starts using another field of the page, add a stand-in for it in `findKeys`.
- The files do not record the coin, so the list uses the coin number in the path. Coins that share a number share a section, such as ETH and BSC or all testnets. Paths without a coin number, such as `m/0/0`, are listed last.
- The page code is in `src/js/address-notes.js` and `src/js/address-notes-list.js`. `src/js/index.js` calls it and provides `findKeys`. The list reads each coin's number from its `setHdCoin(...)` call in `src/js/index.js`; if upstream changes those calls, sections are titled "Coin 2" instead of "LTC - Litecoin".

## Balances

`balances.py` shows the balance and value of every address with a note, with a total at the end. It is separate from the page on purpose: it reads only the note files, so the page stays offline and no mnemonic is needed.

```powershell
python balances.py --notes-dir "D:\my-notes" --currency usd
```

- `--html` also saves the report as a web page and opens it. The page can be sorted and searched, can hide the amounts for a screenshot, and loads nothing from the internet.
- Each web page is kept, as `reports/balances-<date>-<time>.html` in the notes folder, so reports of different days can be compared. Delete the ones you no longer need. `balances_report.html` is the template.
- Supported: BTC, LTC, DOGE, BCH, TRX, ETH, BSC, Arbitrum, Base, Optimism, Polygon and Avalanche. Other notes are listed as not checked.
- An ETH address is also valid on BSC and the five networks after it, so ETH notes are checked on all of them. These networks are shown only if something is there.
- `--testnets` also checks test networks: Testnet3, Testnet4 and Signet for BTC, Sepolia and Hoodi for ETH, BSC Testnet, and Shasta and Nile for TRX. Their coins have no value, so they are listed separately and are not in the total. Their tokens are not shown.
- It also finds the tokens of ETH, TRX and the networks that share ETH addresses. A token counts only if it has a price and at least 10,000 USD of it was traded in the last 24 hours, because anybody can send out worthless tokens with a high price. The other tokens are listed, but not counted.
- Arbitrum, Base, Optimism, Polygon and Avalanche have no free service that lists all tokens of an address. The tool asks a node for the balance of every token that CoinGecko knows on that network. Tokens it does not know are not shown.
- An address that could not be checked is shown as "not available", never as 0, and the total is marked as incomplete.
- Not included: addresses without a note, unconfirmed payments, and staked or lent coins. A BCH address noted in two formats counts twice.
- `--coin BTC,ETH` and `--wallet 731d` check only some notes. `--coin` also leaves out networks: `--coin ETH` does not ask BSC or Arbitrum. `--server BTC=URL` asks your own server instead of the public ones.
- The services are listed in `COINS`. If one fails, the next one is asked. Prices come from CoinGecko, Ethplorer and DefiLlama. Of these, only Ethplorer gets addresses, because it also gives the ETH and BSC balances. The other two learn only which tokens to price.

## Security

- This tool handles mnemonics and private keys. Review unmerged upstream PRs and third-party code line by line before using them, especially changes to `bip39-libs.js`.
- Test only with test mnemonics. Enter real mnemonics only while offline, in a standalone file you built yourself.
- This repo is public. Never commit mnemonics, private keys or personal information.
- "Addresses with Notes" shows private keys, and its Copy buttons put them on the clipboard, where other programs and the Windows clipboard history can read them.
- `balances.py` sends the addresses to public services. They learn your IP address and can tell that the addresses belong together, also across wallets. Use `--wallet`, `--server` or a VPN if that matters.
- Address notes are not encrypted. Anyone who can read the files learns which addresses are yours and what they are for. The web pages of `balances.py --html` also show what they hold. `.gitignore` excludes both; keep it that way.

## Release checklist

- [ ] The title, version number, and links to the original author's releases and source in `src/index.html` now point to this fork
- [ ] Branding changes are in their own commit
- [ ] The tag uses this fork's prefix, for example `wllet-0.1.0`; upstream uses the `0.5.6` format
- [ ] Only that one tag is pushed (`git push origin wllet-0.1.0`), not `git push --tags` as in `release_process.md`
- [ ] Tests pass, and the SHA-256 of the standalone file is published
