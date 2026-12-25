"""Show the balances of the addresses in the note files of notes_server.py.

Usage: python balances.py [--notes-dir FOLDER] [--coin BTC,ETH] [--wallet ID]
                          [--currency usd] [--server BTC=URL]

It only reads the note files and needs no mnemonic or key. It sends the
addresses, and nothing else from the files, to the public services in COINS.
Those services learn your IP address and that the addresses belong together.
Use --server to ask your own node instead.
"""

import argparse
import json
import re
import shutil
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from decimal import ROUND_DOWN, Decimal
from pathlib import Path

from notes_server import (
    CONTROL_CHARACTERS, ROOT, WALLET_ID, NotesFileError, check_folder,
    parse_notes, path_sort_key)

TIMEOUT = 15
PAUSE = 1               # Between two addresses, to stay below the free limits
RETRY_WAIT = 6
MAX_ANSWER = 5 * 1024 * 1024
MAX_NOTE_WIDTH = 24
MAX_UNCOUNTED = 5

# Anybody can make a token with a high price that nobody would pay. So a token
# counts only if this much of it, in USD, was traded in the last 24 hours.
MIN_VOLUME = 10000
MAX_TOKENS = 100        # Ethplorer does not list more with its free key
TRON_USDT = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"

COINGECKO = "https://api.coingecko.com/api/v3/simple"
LLAMA = "https://coins.llama.fi/prices/current/"

# Paths of these purposes have the coin number in second place
COIN_PATH = re.compile(r"m/(?:44|48|49|84|86)'/(\d+)'")

Entry = namedtuple("Entry", "wallet path address note")
Service = namedtuple("Service", "read url")
Coin = namedtuple("Coin", "name symbol price_id address own_server services")
# Tokens are complete only if the service could list all of them
Balance = namedtuple("Balance", "amount tokens complete", defaults=((), True))
# The price is in USD, or None if unknown
Token = namedtuple("Token", "symbol amount price counted")


class ServiceError(Exception):
    """A service did not give a usable answer, so the balance is unknown."""


def fetch(url, data=None):
    """Return the JSON answer of a service. Try once more if it is busy."""
    body = None if data is None else json.dumps(data).encode("utf-8")
    request = urllib.request.Request(url, body, {
        "Content-Type": "application/json", "User-Agent": "balance-check"})
    for wait in [RETRY_WAIT, None]:
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as answer:
                raw = answer.read(MAX_ANSWER)
            return json.loads(raw, parse_float=Decimal)
        except urllib.error.HTTPError as error:
            problem = "HTTP %d" % error.code
            if error.code != 429 and error.code < 500:
                break
        except (OSError, ValueError) as error:
            problem = str(error)
        if wait:
            time.sleep(wait)
    raise ServiceError(problem)


def from_units(units, decimals):
    return Decimal(int(units)).scaleb(-int(decimals))


# Each reader returns the Balance of one address

def read_esplora(url, address):
    stats = fetch("%s/address/%s" % (url, address))["chain_stats"]
    return Balance(from_units(
        stats["funded_txo_sum"] - stats["spent_txo_sum"], 8))


def read_blockcypher(url, address):
    answer = fetch("%s/addrs/%s/balance" % (url, address))
    return Balance(from_units(answer["balance"], 8))


def read_blockchair(url, address):
    address = address.split(":")[-1]
    data = fetch("%s/dashboards/address/%s?limit=0" % (url, address))["data"]
    return Balance(from_units(data[address]["address"]["balance"], 8))


def read_haskoin(url, address):
    answer = fetch("%s/address/%s/balance" % (url, address))
    return Balance(from_units(answer["confirmed"], 8))


def read_evm(url, address):
    """Ask any Ethereum node. It cannot list the tokens of an address."""
    answer = fetch(url, {"jsonrpc": "2.0", "id": 1, "method": "eth_getBalance",
                         "params": [address, "latest"]})
    return Balance(from_units(int(answer["result"], 16), 18), complete=False)


def read_ethplorer(url, address):
    answer = fetch("%s/getAddressInfo/%s?apiKey=freekey" % (url, address))
    tokens = []
    for item in answer.get("tokens", []):
        info = item["tokenInfo"]
        price = info.get("price") or {}
        tokens.append(make_token(
            info.get("symbol"), item["rawBalance"], info.get("decimals") or 0,
            price.get("rate"), price.get("volume24h")))
    return Balance(from_units(answer["ETH"]["rawBalance"], 18), tokens,
                   len(tokens) < MAX_TOKENS)


def read_trongrid(url, address):
    data = fetch("%s/v1/accounts/%s" % (url, address))["data"]
    if data:
        balance, tokens = data[0].get("balance", 0), data[0].get("trc20", [])
    else:
        # An address that never held TRX looks unused here, even with tokens
        answer = fetch("%s/v1/accounts/%s/trc20/balance" % (url, address))
        balance, tokens = 0, answer["data"]
    units = {contract: amount for token in tokens
             for contract, amount in token.items()}
    try:
        return Balance(from_units(balance, 6), make_tron_tokens(units))
    except ServiceError:
        return Balance(from_units(balance, 6), complete=False)


def read_tron_node(url, address):
    answer = fetch("%s/wallet/getaccount" % url,
                   {"address": address, "visible": True})
    return Balance(from_units(answer.get("balance", 0), 6), complete=False)


def make_token(symbol, units, decimals, price, volume):
    # Whoever makes a token chooses its name, so do not print it as it is
    symbol = re.sub(r"[^\x21-\x7e]", "?", str(symbol or "unnamed"))[:12]
    try:
        amount = from_units(units, decimals)
        price = Decimal(price) if price else None
        counted = price is not None and Decimal(volume or 0) >= MIN_VOLUME
        return Token(symbol, amount, price, counted)
    except (ArithmeticError, TypeError, ValueError):
        # One strange token must not hide the other tokens
        return Token(symbol, None, None, False)


def make_tron_tokens(units):
    """TronGrid has only contracts and amounts, so look up the rest."""
    units = {contract: amount for contract, amount in units.items()
             if COINS["TRX"].address.fullmatch(contract) and amount != "0"}
    if not units:
        return []
    known = fetch(LLAMA + ",".join("tron:" + c for c in units))["coins"]
    tokens = []
    for contract, amount in units.items():
        info = known.get("tron:" + contract)
        if info is None:
            tokens.append(Token(contract[:12], None, None, False))
            continue
        volume = MIN_VOLUME
        if contract != TRON_USDT:
            answer = fetch(
                "%s/token_price/tron?contract_addresses=%s&vs_currencies=usd"
                "&include_24hr_vol=true" % (COINGECKO, contract))
            volume = answer.get(contract, {}).get("usd_24h_vol")
        tokens.append(make_token(
            info["symbol"], amount, info["decimals"], info["price"], volume))
    return tokens


BASE58 = "[1-9A-HJ-NP-Za-km-z]"
BECH32 = "[02-9ac-hj-np-z]"
EVM_ADDRESS = re.compile(r"0x[0-9a-fA-F]{40}")
TEST_ADDRESS = re.compile(
    "[2mn]%s{25,34}|tb1%s{6,87}" % (BASE58, BECH32))

COINS = {
    "BTC": Coin(
        "BTC - Bitcoin", "BTC", "bitcoin",
        re.compile("[13]%s{25,34}|bc1%s{6,87}" % (BASE58, BECH32)),
        read_esplora, [
            Service(read_esplora, "https://mempool.space/api"),
            Service(read_esplora, "https://blockstream.info/api")]),
    "LTC": Coin(
        "LTC - Litecoin", "LTC", "litecoin",
        re.compile("[LM3]%s{25,34}|ltc1%s{6,87}" % (BASE58, BECH32)),
        read_esplora, [
            Service(read_esplora, "https://litecoinspace.org/api"),
            Service(read_blockcypher,
                    "https://api.blockcypher.com/v1/ltc/main")]),
    "DOGE": Coin(
        "DOGE - Dogecoin", "DOGE", "dogecoin",
        re.compile("[DA9]%s{25,34}" % BASE58), None, [
            Service(read_blockcypher,
                    "https://api.blockcypher.com/v1/doge/main"),
            Service(read_blockchair, "https://api.blockchair.com/dogecoin")]),
    "ETH": Coin(
        "ETH - Ethereum", "ETH", "ethereum", EVM_ADDRESS, read_evm, [
            Service(read_ethplorer, "https://api.ethplorer.io"),
            Service(read_evm, "https://cloudflare-eth.com"),
            Service(read_evm, "https://1rpc.io/eth")]),
    "BSC": Coin(
        "BSC - Binance Smart Chain", "BNB", "binancecoin", EVM_ADDRESS,
        read_evm, [
            Service(read_ethplorer, "https://api.binplorer.com"),
            Service(read_evm, "https://bsc-dataseed.bnbchain.org"),
            Service(read_evm, "https://1rpc.io/bnb")]),
    "BCH": Coin(
        "BCH - Bitcoin Cash", "BCH", "bitcoin-cash",
        re.compile("(?:bitcoincash:)?[qp]%s{41}|[13]%s{25,34}"
                   % (BECH32, BASE58)), None, [
            Service(read_haskoin, "https://api.haskoin.com/bch"),
            Service(read_blockchair,
                    "https://api.blockchair.com/bitcoin-cash")]),
    "TRX": Coin(
        "TRX - Tron", "TRX", "tron", re.compile("T%s{33}" % BASE58),
        read_tron_node, [
            Service(read_trongrid, "https://api.trongrid.io"),
            Service(read_tron_node, "https://tron-rpc.publicnode.com")]),
    "TEST3": Coin(
        "BTC - Bitcoin Testnet3", "tBTC", None, TEST_ADDRESS, read_esplora,
        [Service(read_esplora, "https://mempool.space/testnet/api")]),
    "TEST4": Coin(
        "BTC - Bitcoin Testnet4", "tBTC", None, TEST_ADDRESS, read_esplora,
        [Service(read_esplora, "https://mempool.space/testnet4/api")]),
}

# Coin number in the path to the coins that use it
COIN_NUMBERS = {0: ["BTC"], 2: ["LTC"], 3: ["DOGE"], 60: ["ETH", "BSC"],
                145: ["BCH"], 195: ["TRX"], 1: ["TEST3", "TEST4"]}


def find_coins(path, address):
    """Return the coins to check. Without a coin number, go by the address."""
    match = COIN_PATH.match(path)
    choices = ([COIN_NUMBERS.get(int(match[1]), [])] if match
               else COIN_NUMBERS.values())
    for keys in choices:
        found = [key for key in keys if COINS[key].address.fullmatch(address)]
        if found:
            return found
    return []


def load_entries(folder, wallet=""):
    entries = []
    for file in sorted(folder.glob("address-notes-*.txt")):
        wallet_id = file.stem[len("address-notes-"):]
        if WALLET_ID.fullmatch(wallet_id) and wallet_id.startswith(wallet):
            notes = parse_notes(file.read_bytes(), file.name)
            for path, address in sorted(
                    notes, key=lambda key: (path_sort_key(key[0]), key[1])):
                note = CONTROL_CHARACTERS.sub(" ", notes[path, address])
                entries.append(Entry(wallet_id, path, address, note))
    return entries


def group_by_coin(entries, only=None):
    """Return the entries of each coin, and those that cannot be checked."""
    groups, unsupported = {}, []
    for entry in entries:
        keys = find_coins(entry.path, entry.address)
        if not keys:
            unsupported.append(entry)
        for key in keys:
            if only is None or key in only:
                groups.setdefault(key, []).append(entry)
    return {key: groups[key] for key in COINS if key in groups}, unsupported


def check_coin(services, addresses):
    """Return the Balance of each address, or None if no service knows it."""
    services = list(services)
    balances = {}
    for address in addresses:
        if balances:
            time.sleep(PAUSE)
        balances[address] = None
        for service in list(services):
            try:
                balances[address] = service.read(service.url, address)
                break
            except ServiceError:
                # Do not wait for it again, unless it is the only one
                if len(services) > 1:
                    services.remove(service)
            except (ArithmeticError, AttributeError, LookupError, TypeError,
                    ValueError):
                pass    # Not the answer we know, so try the next service
    return balances


def load_prices(currency):
    """Return prices by CoinGecko name, and the value of 1 USD, or nothing."""
    names = [coin.price_id for coin in COINS.values() if coin.price_id]
    try:
        answer = fetch("%s/price?ids=%s&vs_currencies=usd,%s"
                       % (COINGECKO, ",".join(names), currency))
        prices = {name: Decimal(answer[name][currency]) for name in names}
        return prices, prices["bitcoin"] / Decimal(answer["bitcoin"]["usd"])
    except (ServiceError, ArithmeticError, LookupError, TypeError):
        return {}, None


def format_amount(amount):
    if amount is None:
        return "?"
    if 0 < amount < Decimal("1e-8"):
        return "<0.00000001"
    text = "{:,.8f}".format(amount.quantize(Decimal("1e-8"), ROUND_DOWN)
                            if amount < Decimal("1e18") else amount)
    return text.rstrip("0").rstrip(".")


def format_value(value):
    return "-" if value is None else "{:,.2f}".format(value)


def text_width(text):
    """Chinese and similar characters take two columns."""
    return sum(0 if unicodedata.combining(c) else
               2 if unicodedata.east_asian_width(c) in "WF" else 1
               for c in text)


def shorten(text, width):
    if text_width(text) <= width:
        return text
    while text_width(text) > width - 3:
        text = text[:-1]
    return text + "..."


def format_table(rows, right=()):
    """Align the columns. The columns in right are aligned to the right."""
    widths = [max(text_width(cell) for cell in column)
              for column in zip(*rows)]
    lines = []
    for row in rows:
        cells = []
        for i, (cell, width) in enumerate(zip(row, widths)):
            space = " " * (width - text_width(cell))
            cells.append(space + cell if i in right else cell + space)
        lines.append("  ".join(cells).rstrip())
    return lines


def make_report(groups, unsupported, balances, prices, usd, currency,
                columns=None):
    """Return the lines to print: the details, then the totals.

    Addresses are shortened if the lines are longer than columns.
    """
    arguments = (groups, unsupported, balances, prices, usd, currency)
    lines = make_lines(*arguments, short=False)
    if columns and max(map(text_width, lines)) >= columns:
        lines = make_lines(*arguments, short=True)
    return lines


def make_lines(groups, unsupported, balances, prices, usd, currency, short):
    def place(entry):
        address = entry.address
        if short and len(address) > 20:
            address = address[:10] + "..." + address[-6:]
        return [shorten(entry.note, MAX_NOTE_WIDTH), entry.path, address]

    lines, summary, problems = [], [], []
    several_wallets = len({entry.wallet for entries in groups.values()
                           for entry in entries}) > 1
    total = Decimal(0)
    for key, entries in groups.items():
        coin = COINS[key]
        price = prices.get(coin.price_id)
        rows, extra = [], {}
        coin_amount = token_value = Decimal(0)
        seen = set()
        for entry in entries:
            balance = balances[key][entry.address]
            # The same address can be in several files, but counts only once
            repeated = entry.address.lower() in seen
            seen.add(entry.address.lower())
            columns = place(entry)
            if several_wallets:
                columns.insert(0, entry.wallet[:6])
            if repeated:
                rows.append(["(same address)", "", ""] + columns)
                continue
            if balance is None:
                rows.append(["not available", "", ""] + columns)
                problems.append("%s balance of %s" % (key, entry.address))
                continue
            coin_amount += balance.amount
            rows.append([
                format_amount(balance.amount), coin.symbol,
                format_value(price and balance.amount * price)] + columns)
            if not balance.complete:
                problems.append("some or all %s tokens of %s"
                                % (key, entry.address))
            counted, uncounted = [], []
            for token in balance.tokens:
                value = (token.amount * token.price * usd
                         if usd and token.price is not None else None)
                (counted if token.counted else uncounted).append(
                    (value or Decimal(0), token))
            token_value += sum(value for value, _ in counted)
            for value, token in sorted(counted, key=lambda t: -t[0]):
                if value >= Decimal("0.01") or not usd:
                    rows.append([
                        format_amount(token.amount), token.symbol,
                        format_value(value if usd else None)]
                        + [""] * len(columns))
            if uncounted:
                extra[len(rows) - 1] = describe_uncounted(uncounted, currency)
        table = format_table(rows, right=(0, 2))
        lines += ["", coin.name]
        for i, line in enumerate(table):
            lines.append("  " + line)
            if i in extra:
                lines.append("    " + extra[i])
        found = [balances[key][entry.address] for entry in entries]
        value = coin_amount * price if price and any(found) else None
        text = format_amount(coin_amount) if any(found) else "not available"
        if any(found) and not all(found):
            text = "at least " + text
        summary.append([coin.name, text, coin.symbol, format_value(value)])
        total += value or 0
        if token_value:
            summary.append(["  tokens", "", "", format_value(token_value)])
            total += token_value
    if unsupported:
        lines += ["", "Not checked, because the coin is not supported"]
        lines += ["  " + line for line in format_table(
            [place(entry) for entry in unsupported])]
    if summary:
        summary.append(["Total (incomplete)" if problems else "Total", "", "",
                        format_value(total if usd else None)])
        lines += ["", "Summary in %s" % currency.upper()]
        lines += ["  " + line for line in format_table(summary, right=(1, 3))]
    if not usd:
        lines += ["", "No prices could be loaded, so there is no total."]
    if problems:
        lines += ["", "INCOMPLETE. These could not be checked and are missing "
                      "in the total:"]
        lines += ["  " + problem for problem in problems]
    return lines


def describe_uncounted(tokens, currency):
    tokens = sorted(tokens, key=lambda token: -token[0])
    names = [token.symbol if value < 1 else "%s (%s %s on paper)" % (
        token.symbol, format_value(value), currency.upper())
        for value, token in tokens[:MAX_UNCOUNTED]]
    if len(tokens) > MAX_UNCOUNTED:
        names.append("%d more" % (len(tokens) - MAX_UNCOUNTED))
    return "Tokens not counted, no price or hardly traded: " + ", ".join(names)


def parse_coins(text):
    keys = [key.strip().upper() for key in text.split(",")]
    for key in keys:
        if key not in COINS:
            raise argparse.ArgumentTypeError(
                "unknown coin %s, choose from %s" % (key, ", ".join(COINS)))
    return keys


def parse_server(text):
    key, _, url = text.partition("=")
    key = key.upper()
    if key not in COINS or COINS[key].own_server is None:
        raise argparse.ArgumentTypeError(
            "give it as COIN=URL with one of these coins: %s" % ", ".join(
                key for key in COINS if COINS[key].own_server))
    if not re.match(r"https?://", url):
        raise argparse.ArgumentTypeError("%s is not a http(s) URL" % url)
    return key, url.rstrip("/")


def parse_currency(text):
    if not re.fullmatch(r"[A-Za-z]{3}", text):
        raise argparse.ArgumentTypeError("give a code such as usd or twd")
    return text.lower()


def main():
    parser = argparse.ArgumentParser(
        description="Show the balances of the addresses in the note files.")
    parser.add_argument("--notes-dir", metavar="FOLDER",
                        help="read the notes in this folder")
    parser.add_argument("--coin", type=parse_coins, metavar="BTC,ETH",
                        help="check only these coins: " + ", ".join(COINS))
    parser.add_argument("--wallet", default="", metavar="ID",
                        help="check only the file with this id, "
                             "or the start of it")
    parser.add_argument("--currency", type=parse_currency, default="usd",
                        help="show values in this currency, such as twd")
    parser.add_argument("--server", type=parse_server, action="append",
                        default=[], metavar="COIN=URL",
                        help="ask only this server for the coin: the address "
                             "of an Esplora or mempool API for BTC and LTC, "
                             "or of a node for ETH, BSC and TRX")
    args = parser.parse_args()
    # Notes can have characters that a redirected output cannot show
    sys.stdout.reconfigure(errors="replace")
    folder = Path(args.notes_dir or ROOT / "notes").absolute()
    try:
        check_folder(folder)
        entries = load_entries(folder, args.wallet)
    except (NotesFileError, OSError) as error:
        sys.exit(str(error))
    groups, unsupported = group_by_coin(entries, args.coin)
    services = {key: COINS[key].services for key in groups}
    for key, url in args.server:
        services[key] = [Service(COINS[key].own_server, url)]
    print("Notes: %s" % folder)
    print("%s, %d addresses with a note in %d wallets" % (
        datetime.now().strftime("%Y-%m-%d %H:%M"), len(entries),
        len({entry.wallet for entry in entries})))
    if not groups:
        print("There is nothing to check.")
        return
    print("Checking ...", flush=True)
    with ThreadPoolExecutor(len(groups) + 1) as pool:
        loading = pool.submit(load_prices, args.currency)
        checks = {key: pool.submit(
            check_coin, services[key],
            list(dict.fromkeys(entry.address for entry in group)))
            for key, group in groups.items()}
        balances = {key: check.result() for key, check in checks.items()}
        prices, usd = loading.result()
    columns = (shutil.get_terminal_size().columns if sys.stdout.isatty()
               else None)
    print("\n".join(make_report(
        groups, unsupported if args.coin is None else [], balances, prices,
        usd, args.currency, columns)))


if __name__ == "__main__":
    main()
