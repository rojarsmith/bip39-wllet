"""Show the balances of the addresses in the note files of notes_server.py.

Usage: python balances.py [--notes-dir FOLDER] [--coin BTC,ETH] [--wallet ID]
                          [--currency usd] [--testnets] [--server BTC=URL]

It only reads the note files and needs no mnemonic or key. It sends the
addresses, and nothing else from the files, to the public services in COINS.
Those services learn your IP address and that the addresses belong together.
Use --server to ask your own node instead.
"""

import argparse
import http.client
import json
import re
import shutil
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from decimal import ROUND_DOWN, Decimal
from pathlib import Path
from threading import Lock

from notes_server import (
    CONTROL_CHARACTERS, ROOT, WALLET_ID, NotesFileError, check_folder,
    parse_notes, path_sort_key)

TIMEOUT = 15
PAUSE = 1               # Between two addresses, to stay below the free limits
RETRY_WAIT = 6
MAX_WAIT = 90           # Give up if a service asks to wait longer
MAX_ANSWER = 30 * 1024 * 1024    # The list of all tokens has 4 MB
MAX_NOTE_WIDTH = 24
MAX_UNCOUNTED = 5
MAX_PROBLEMS = 3        # Addresses to list for each kind of problem

# Anybody can make a token with a high price that nobody would pay. So a token
# counts only if this much of it, in USD, was traded in the last 24 hours.
MIN_VOLUME = 10000
MAX_TOKENS = 100        # Ethplorer does not list more with its free key
MAX_CALLS = 500         # Token balances to ask a node for in one request
MAX_PRICES = 400        # Token prices to ask for in one request

# This contract is on all networks below. It passes one request on to many
# contracts: tryAggregate(bool requireSuccess, (address, bytes)[] calls)
MULTICALL = "0xcA11bde05977b3631167028862bE2a173976CA11"
TRY_AGGREGATE = "0xbce38bd7"
BALANCE_OF = "70a08231"
DECIMALS = "313ce567"

COINGECKO = "https://api.coingecko.com/api/v3"
LLAMA = "https://coins.llama.fi/prices/current/"

# Paths of these purposes have the coin number in second place
COIN_PATH = re.compile(r"m/(?:44|48|49|84|86)'/(\d+)'")

Entry = namedtuple("Entry", "wallet path address note")
Service = namedtuple("Service", "read url")
Coin = namedtuple("Coin", "name symbol price_id address own_server services")
# Tokens are complete only if the service could list all of them
Balance = namedtuple("Balance", "amount tokens complete", defaults=((), True))
# The price is in USD, or None if unknown. Tokens with a CoinGecko name in
# coin_id get their price later, for all networks together.
Token = namedtuple("Token", "symbol amount price counted coin_id",
                   defaults=(None, False, None))


class ServiceError(Exception):
    """A service did not give a usable answer, so the balance is unknown."""


def fetch(url, data=None):
    """Return the JSON answer of a service. Try once more if it is busy."""
    body = None if data is None else json.dumps(data).encode("utf-8")
    request = urllib.request.Request(url, body, {
        "Content-Type": "application/json", "User-Agent": "balance-check"})
    for last in [False, True]:
        wait = RETRY_WAIT
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as answer:
                raw = answer.read(MAX_ANSWER)
            return json.loads(raw, parse_float=Decimal)
        except urllib.error.HTTPError as error:
            problem = "HTTP %d" % error.code
            if error.code != 429 and error.code < 500:
                break
            asked = error.headers.get("Retry-After") or ""
            if asked.isdecimal():
                wait = max(wait, int(asked) + 1)
        except (OSError, ValueError, http.client.HTTPException) as error:
            problem = str(error)
        if last or wait > MAX_WAIT:
            break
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
    """Ask an Ethereum node for the balance without tokens."""
    units = call_node(url, "eth_getBalance", address, "latest")
    return Balance(from_units(int(units, 16), 18))


def evm_reader(platform):
    """Return a reader that asks an Ethereum node, and also finds tokens."""
    def read(url, address):
        balance = read_evm(url, address)
        try:
            return balance._replace(
                tokens=find_evm_tokens(url, platform, address))
        except (ServiceError, LookupError, TypeError, ValueError):
            return balance._replace(complete=False)
    return read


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
    except (ServiceError, LookupError, TypeError):
        return Balance(from_units(balance, 6), complete=False)


def read_tron_node(url, address):
    answer = fetch("%s/wallet/getaccount" % url,
                   {"address": address, "visible": True})
    return Balance(from_units(answer.get("balance", 0), 6), complete=False)


def clean_symbol(symbol):
    """Whoever makes a token chooses its name, so do not print it as it is."""
    return re.sub(r"[^\x21-\x7e]", "?", str(symbol or "unnamed"))[:12]


def make_token(symbol, units, decimals, price=None, volume=None, coin_id=None):
    symbol = clean_symbol(symbol)
    try:
        amount = from_units(units, decimals)
        price = Decimal(price) if price else None
        counted = price is not None and Decimal(volume or 0) >= MIN_VOLUME
        return Token(symbol, amount, price, counted, coin_id)
    except (ArithmeticError, TypeError, ValueError):
        # One strange token must not hide the other tokens
        return Token(symbol, None)


def call_node(url, method, *params):
    return fetch(url, {"jsonrpc": "2.0", "id": 1, "method": method,
                       "params": params})["result"]


def call_contracts(url, contracts, data):
    """Send the same call to many contracts. Return the number each gives."""
    numbers = {}
    for start in range(0, len(contracts), MAX_CALLS):
        part = contracts[start:start + MAX_CALLS]
        answer = call_node(url, "eth_call", {
            "to": MULTICALL, "data": encode_calls(part, data)}, "latest")
        numbers.update(zip(part, decode_numbers(answer, len(part))))
    return numbers


def encode_calls(contracts, data):
    def word(number):
        return "%064x" % number

    size = len(data) // 2
    data += "0" * (-len(data) % 64)
    calls = [word(int(contract, 16)) + word(64) + word(size) + data
             for contract in contracts]
    # The list starts with the place of each call, counted after its length
    places = [word(32 * len(calls) + i * len(calls[0]) // 2)
              for i in range(len(calls))]
    return (TRY_AGGREGATE + word(0) + word(64) + word(len(calls))
            + "".join(places) + "".join(calls))


def decode_numbers(answer, count):
    """Return the numbers in the answer, with None for calls that failed."""
    raw = bytes.fromhex(answer[2:])

    def number(at):
        if at + 32 > len(raw):
            raise ValueError("the answer is too short")
        return int.from_bytes(raw[at:at + 32], "big")

    if number(32) != count:
        raise ValueError("the answer has another length")
    numbers = []
    for i in range(count):
        at = 64 + number(64 + 32 * i)
        worked = number(at) and number(at + 64) >= 32
        numbers.append(number(at + 96) if worked else None)
    return numbers


listed_tokens = {}
listed_tokens_lock = Lock()


def load_listed_tokens():
    """Return the tokens CoinGecko knows, by network and contract.

    Other tokens have no price, so it is no loss that they are not found.
    """
    with listed_tokens_lock:
        if not listed_tokens:
            listed_tokens["loaded"] = {}    # Do not try again if it fails
            for coin in fetch(COINGECKO + "/coins/list?include_platform=true"):
                for platform, contract in (coin["platforms"] or {}).items():
                    contract = contract or ""
                    if platform != "tron":
                        contract = contract.lower()
                        # The first few addresses belong to the network, such
                        # as a contract that repeats the POL balance
                        if (not EVM_ADDRESS.fullmatch(contract)
                                or int(contract, 16) <= 0xffff):
                            continue
                    listed_tokens.setdefault(platform, {})[contract] = coin
    return listed_tokens


def find_evm_tokens(url, platform, address):
    listed = load_listed_tokens()[platform]
    units = call_contracts(url, list(listed),
                           BALANCE_OF + address[2:].lower().rjust(64, "0"))
    held = [contract for contract, amount in units.items() if amount]
    decimals = call_contracts(url, held, DECIMALS)
    return [make_token(listed[contract]["symbol"].upper(), units[contract],
                       decimals[contract], coin_id=listed[contract]["id"])
            for contract in held]


def price_tokens(balances):
    """Add the prices of the tokens that nodes found, on all networks."""
    names = sorted({token.coin_id for found in balances.values()
                    for balance in found.values() if balance
                    for token in balance.tokens if token.coin_id})
    prices, complete = {}, True
    try:
        for start in range(0, len(names), MAX_PRICES):
            part = ",".join(names[start:start + MAX_PRICES])
            prices.update(fetch(
                "%s/simple/price?vs_currencies=usd&include_24hr_vol=true"
                "&ids=%s" % (COINGECKO, urllib.parse.quote(part))))
    except (ServiceError, TypeError, ValueError):
        complete = False

    def add_price(token):
        info = prices.get(token.coin_id)
        if info is None or token.amount is None:
            return token
        price, volume = info.get("usd"), info.get("usd_24h_vol") or 0
        return token._replace(price=Decimal(price) if price else None,
                              counted=bool(price) and volume >= MIN_VOLUME)

    def add_prices(balance):
        if balance is None or not any(t.coin_id for t in balance.tokens):
            return balance
        return Balance(balance.amount, list(map(add_price, balance.tokens)),
                       balance.complete and complete)

    return {key: {address: add_prices(balance)
                  for address, balance in found.items()}
            for key, found in balances.items()}


def make_tron_tokens(units):
    """TronGrid has only contracts and amounts, so look up the rest."""
    units = {contract: amount for contract, amount in units.items()
             if TRON_ADDRESS.fullmatch(contract) and amount != "0"}
    if not units:
        return []
    listed = load_listed_tokens()["tron"]
    known = fetch(LLAMA + ",".join("tron:" + c for c in units))["coins"]
    tokens = []
    for contract, amount in units.items():
        info = known.get("tron:" + contract)
        if info is None:
            tokens.append(Token(contract[:12], None))
            continue
        coin = listed.get(contract, {})
        tokens.append(make_token(info["symbol"], amount, info["decimals"],
                                 info["price"], coin_id=coin.get("id")))
    return tokens


BASE58 = "[1-9A-HJ-NP-Za-km-z]"
BECH32 = "[02-9ac-hj-np-z]"
EVM_ADDRESS = re.compile(r"0x[0-9a-fA-F]{40}")
TRON_ADDRESS = re.compile("T%s{33}" % BASE58)
TEST_ADDRESS = re.compile(
    "[2mn]%s{25,34}|tb1%s{6,87}" % (BASE58, BECH32))


def evm_coin(name, symbol, price_id, platform, services):
    """Services are URLs of nodes, or a Service that is asked first."""
    read = evm_reader(platform)
    return Coin(name, symbol, price_id, EVM_ADDRESS, read, [
        Service(read, service) if isinstance(service, str) else service
        for service in services])


def testnet(name, symbol, address, read, urls):
    """Coins of test networks have no value, so there is no price."""
    return Coin(name, symbol, None, address, read,
                [Service(read, url) for url in urls])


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
    "ETH": evm_coin(
        "ETH - Ethereum", "ETH", "ethereum", "ethereum", [
            Service(read_ethplorer, "https://api.ethplorer.io"),
            "https://cloudflare-eth.com", "https://1rpc.io/eth"]),
    "BSC": evm_coin(
        "BSC - Binance Smart Chain", "BNB", "binancecoin",
        "binance-smart-chain", [
            Service(read_ethplorer, "https://api.binplorer.com"),
            "https://bsc-dataseed.bnbchain.org", "https://1rpc.io/bnb"]),
    "ARB": evm_coin(
        "ARB - Arbitrum One", "ETH", "ethereum", "arbitrum-one", [
            "https://arb1.arbitrum.io/rpc",
            "https://arbitrum-one-rpc.publicnode.com"]),
    "BASE": evm_coin(
        "BASE - Base", "ETH", "ethereum", "base", [
            "https://mainnet.base.org", "https://base-rpc.publicnode.com"]),
    "OP": evm_coin(
        "OP - Optimism", "ETH", "ethereum", "optimistic-ethereum", [
            "https://mainnet.optimism.io",
            "https://optimism-rpc.publicnode.com"]),
    "POL": evm_coin(
        "POL - Polygon", "POL", "polygon-ecosystem-token", "polygon-pos", [
            "https://polygon-bor-rpc.publicnode.com",
            "https://1rpc.io/matic"]),
    "AVAX": evm_coin(
        "AVAX - Avalanche C-Chain", "AVAX", "avalanche-2", "avalanche", [
            "https://api.avax.network/ext/bc/C/rpc",
            "https://avalanche-c-chain-rpc.publicnode.com"]),
    "BCH": Coin(
        "BCH - Bitcoin Cash", "BCH", "bitcoin-cash",
        re.compile("(?:bitcoincash:)?[qp]%s{41}|[13]%s{25,34}"
                   % (BECH32, BASE58)), None, [
            Service(read_haskoin, "https://api.haskoin.com/bch"),
            Service(read_blockchair,
                    "https://api.blockchair.com/bitcoin-cash")]),
    "TRX": Coin(
        "TRX - Tron", "TRX", "tron", TRON_ADDRESS,
        read_tron_node, [
            Service(read_trongrid, "https://api.trongrid.io"),
            Service(read_tron_node, "https://tron-rpc.publicnode.com")]),
    "TEST3": testnet(
        "Bitcoin Testnet3", "tBTC", TEST_ADDRESS, read_esplora,
        ["https://mempool.space/testnet/api"]),
    "TEST4": testnet(
        "Bitcoin Testnet4", "tBTC", TEST_ADDRESS, read_esplora,
        ["https://mempool.space/testnet4/api"]),
    "SIGNET": testnet(
        "Bitcoin Signet", "sBTC", TEST_ADDRESS, read_esplora,
        ["https://mempool.space/signet/api"]),
    "SEPOLIA": testnet(
        "Ethereum Sepolia", "ETH", EVM_ADDRESS, read_evm,
        ["https://ethereum-sepolia-rpc.publicnode.com",
         "https://1rpc.io/sepolia"]),
    "HOODI": testnet(
        "Ethereum Hoodi", "ETH", EVM_ADDRESS, read_evm,
        ["https://ethereum-hoodi-rpc.publicnode.com",
         "https://rpc.hoodi.ethpandaops.io"]),
    "BSCTEST": testnet(
        "BSC Testnet", "tBNB", EVM_ADDRESS, read_evm,
        ["https://bsc-testnet-dataseed.bnbchain.org"]),
    "SHASTA": testnet(
        "Tron Shasta", "TRX", TRON_ADDRESS, read_tron_node,
        ["https://api.shasta.trongrid.io"]),
    "NILE": testnet(
        "Tron Nile", "TRX", TRON_ADDRESS, read_tron_node,
        ["https://nile.trongrid.io"]),
}

# An address of the first network is also valid on the others
EVM_NETWORKS = ["ETH", "BSC", "ARB", "BASE", "OP", "POL", "AVAX"]
EVM_TESTNETS = ["SEPOLIA", "HOODI", "BSCTEST"]

# Coin number in the path to the coins that use it
COIN_NUMBERS = {
    0: ["BTC"], 2: ["LTC"], 3: ["DOGE"], 60: EVM_NETWORKS + EVM_TESTNETS,
    145: ["BCH"], 195: ["TRX", "SHASTA", "NILE"],
    1: ["TEST3", "TEST4", "SIGNET"] + EVM_TESTNETS}


def is_testnet(key):
    return COINS[key].price_id is None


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


def group_by_coin(entries, only=None, testnets=False):
    """Return the entries of each coin to check, and those of no coin.

    The third result has the entries that are only on test networks, if these
    are not checked.
    """
    def choose(keys):
        chosen = [key for key in keys
                  if (key in only if only else not is_testnet(key))]
        # Do not send the addresses of coins that were not asked for
        if testnets and (chosen or not only):
            chosen += [key for key in keys
                       if is_testnet(key) and key not in chosen]
        return chosen

    groups, unsupported, only_testnets = {}, [], []
    for entry in entries:
        keys = find_coins(entry.path, entry.address)
        if not keys:
            unsupported.append(entry)
        elif not only and not choose(keys):
            only_testnets.append(entry)
        for key in choose(keys):
            groups.setdefault(key, []).append(entry)
    return ({key: groups[key] for key in COINS if key in groups},
            unsupported, only_testnets)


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
                balance = service.read(service.url, address)
            except ServiceError:
                # Do not wait for it again, unless it is the only one
                if len(services) > 1:
                    services.remove(service)
                continue
            except (ArithmeticError, AttributeError, LookupError, TypeError,
                    ValueError):
                continue    # Not the answer we know
            # If tokens are missing, another service may still know them
            if balances[address] is None or balance.complete:
                balances[address] = balance
            if balance.complete:
                break
    return balances


def load_prices(currency):
    """Return prices by CoinGecko name, and the value of 1 USD, or nothing."""
    names = [coin.price_id for coin in COINS.values() if coin.price_id]
    try:
        answer = fetch("%s/simple/price?ids=%s&vs_currencies=usd,%s"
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


def make_report(groups, unsupported, only_testnets, balances, prices, usd,
                currency, columns=None):
    """Return the lines to print: the details, then the totals.

    Addresses are shortened if the lines are longer than columns.
    """
    for short in [False, True]:
        report = Report(groups, balances, prices, usd, currency, short)
        for key in groups:
            if not is_testnet(key):
                report.add_coin(key)
        report.add_testnets([key for key in groups if is_testnet(key)])
        report.add_entries("Not checked, because the coin is not supported",
                           unsupported)
        report.add_entries("Not checked, because these are on test networks. "
                           "Use --testnets to check them", only_testnets)
        report.add_summary()
        if not columns or max(map(text_width, report.lines)) < columns:
            break
    return report.lines


def is_empty(balance):
    return (balance is not None and balance.complete and not balance.amount
            and not balance.tokens)


class Report:

    def __init__(self, groups, balances, prices, usd, currency, short):
        self.groups = groups
        self.balances = balances
        self.prices = prices
        self.usd = usd
        self.currency = currency.upper()
        self.short = short
        self.several_wallets = len({entry.wallet for group in groups.values()
                                    for entry in group}) > 1
        self.total = Decimal(0)
        self.lines = []
        self.summary = []
        self.empty = []
        self.problems = {}

    def place(self, entry):
        address = entry.address
        if self.short and len(address) > 20:
            address = address[:10] + "..." + address[-6:]
        wallet = [entry.wallet[:6]] if self.several_wallets else []
        return wallet + [shorten(entry.note, MAX_NOTE_WIDTH), entry.path,
                         address]

    def once(self, key):
        """Return the entries of a coin, and whether each address repeats.

        The same address can be in several files, but counts only once.
        """
        seen = set()
        for entry in self.groups[key]:
            address = entry.address.lower()
            yield entry, address in seen
            seen.add(address)

    def add_problem(self, problem, entry):
        self.problems.setdefault(problem, []).append(entry.address)

    def add_coin(self, key):
        coin = COINS[key]
        price = self.prices.get(coin.price_id)
        # An address of ETH is valid on these too, but often not used there
        only_used = key in EVM_NETWORKS[1:]
        rows, notes, found = [], {}, []
        amount = token_value = Decimal(0)
        for entry, repeated in self.once(key):
            balance = self.balances[key][entry.address]
            if only_used and (repeated or is_empty(balance)):
                continue
            if repeated:
                rows.append(["(same address)", "", ""] + self.place(entry))
                continue
            found.append(balance)
            if balance is None:
                rows.append(["not available", "", ""] + self.place(entry))
                self.add_problem("%s balance" % key, entry)
                continue
            amount += balance.amount
            rows.append([
                format_amount(balance.amount), coin.symbol,
                format_value(price and balance.amount * price)]
                + self.place(entry))
            if not balance.complete:
                self.add_problem("some or all %s tokens" % key, entry)
            value, token_rows, note = self.describe_tokens(balance.tokens)
            token_value += value
            rows += [row + [""] * (len(rows[0]) - 3) for row in token_rows]
            if note:
                notes[len(rows) - 1] = note
        if not rows:
            self.empty.append(coin.name)
            return
        self.lines += ["", coin.name]
        for i, line in enumerate(format_table(rows, right=(0, 2))):
            self.lines.append("  " + line)
            if i in notes:
                self.lines.append("    " + notes[i])
        value = amount * price if price and any(found) else None
        text = format_amount(amount) if any(found) else "not available"
        if any(found) and not all(found):
            text = "at least " + text
        self.summary.append([coin.name, text, coin.symbol,
                             format_value(value)])
        if token_value:
            self.summary.append(["  tokens", "", "",
                                 format_value(token_value)])
        self.total += (value or 0) + token_value

    def describe_tokens(self, tokens):
        """Return the value of the tokens that count, their rows and a note."""
        counted, uncounted = [], []
        for token in tokens:
            value = Decimal(0)
            if self.usd and token.price is not None:
                value = token.amount * token.price * self.usd
            (counted if token.counted else uncounted).append((value, token))
        counted.sort(key=lambda item: -item[0])
        rows = [[format_amount(token.amount), token.symbol,
                 format_value(value if self.usd else None)]
                for value, token in counted
                if value >= Decimal("0.01") or not self.usd]
        return (sum(value for value, _ in counted), rows,
                describe_uncounted(uncounted, self.currency))

    def add_testnets(self, keys):
        """Show only what was found. It is not part of the total."""
        rows, empty = [], []
        for key in keys:
            coin = COINS[key]
            before = len(rows)
            for entry, repeated in self.once(key):
                balance = self.balances[key][entry.address]
                if balance is None:
                    rows.append(["not available", "", coin.name]
                                + self.place(entry))
                elif balance.amount and not repeated:
                    rows.append([format_amount(balance.amount), coin.symbol,
                                 coin.name] + self.place(entry))
            if len(rows) == before:
                empty.append(coin.name)
        if keys:
            self.lines += ["", "Test networks, without value and not in the "
                               "total"]
            self.lines += ["  " + line
                           for line in format_table(rows, right=(0,))]
        if empty:
            self.lines.append("  Nothing on " + ", ".join(empty))

    def add_entries(self, title, entries):
        if entries:
            self.lines += ["", title]
            self.lines += ["  " + line for line in format_table(
                [self.place(entry) for entry in entries])]

    def add_summary(self):
        if self.empty:
            self.lines += ["", "Nothing on " + ", ".join(self.empty)]
        if self.summary:
            self.summary.append([
                "Total (incomplete)" if self.problems else "Total", "", "",
                format_value(self.total if self.usd else None)])
            self.lines += ["", "Summary in %s" % self.currency]
            self.lines += ["  " + line for line in format_table(
                self.summary, right=(1, 3))]
            if not self.usd:
                self.lines += ["", "No prices could be loaded, so there is no "
                                   "total."]
        if self.problems:
            self.lines += ["", "INCOMPLETE. These could not be checked and "
                               "are missing in the total:"]
            for problem, addresses in self.problems.items():
                if len(addresses) > MAX_PROBLEMS:
                    addresses = ["%d addresses" % len(addresses)]
                self.lines += ["  %s of %s" % (problem, address)
                               for address in addresses]


def describe_uncounted(tokens, currency):
    if not tokens:
        return ""
    tokens = sorted(tokens, key=lambda token: -token[0])
    names = [token.symbol if value < 1 else "%s (%s %s on paper)" % (
        token.symbol, format_value(value), currency)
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
    parser.add_argument("--testnets", action="store_true",
                        help="also check the test networks of these coins, "
                             "which have no value")
    parser.add_argument("--server", type=parse_server, action="append",
                        default=[], metavar="COIN=URL",
                        help="ask only this server for the coin: the address "
                             "of an Esplora or mempool API for BTC and LTC, "
                             "or of a node for TRX and Ethereum networks")
    args = parser.parse_args()
    # Notes can have characters that a redirected output cannot show
    sys.stdout.reconfigure(errors="replace")
    folder = Path(args.notes_dir or ROOT / "notes").absolute()
    try:
        check_folder(folder)
        entries = load_entries(folder, args.wallet)
    except (NotesFileError, OSError) as error:
        sys.exit(str(error))
    groups, unsupported, only_testnets = group_by_coin(
        entries, args.coin, args.testnets)
    if args.coin:
        unsupported = only_testnets = []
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
    print("Checking %d networks, please wait ..." % len(groups), flush=True)
    with ThreadPoolExecutor(len(groups) + 1) as pool:
        loading = pool.submit(load_prices, args.currency)
        checks = {key: pool.submit(
            check_coin, services[key],
            list(dict.fromkeys(entry.address for entry in group)))
            for key, group in groups.items()}
        balances = price_tokens(
            {key: check.result() for key, check in checks.items()})
        prices, usd = loading.result()
    columns = (shutil.get_terminal_size().columns if sys.stdout.isatty()
               else None)
    print("\n".join(make_report(
        groups, unsupported, only_testnets, balances, prices, usd,
        args.currency, columns)))


if __name__ == "__main__":
    main()
