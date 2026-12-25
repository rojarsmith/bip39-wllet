# Usage: python tests/test_balances.py
# The answers of the services are made up here, so nothing is sent.

import contextlib
import io
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import balances
from balances import COINS, Entry, Service, ServiceError
from notes_server import NotesFileError

ID = "731d54151a3e1dd5"
OTHER_ID = "44b22605746f768f"
BTC = "1LqBGSKuX5yYUonjxT5qGfpUsXKYYWeabA"
BTC_2 = "bc1qcr8te4kr609gcawutmrza0j4xv80jy8z306fyu"
ETH = "0x9858EfFD232B4033E47d90003D41EC34EcaEda94"
BCH = "bitcoincash:qqyx49mu0kkn9ftfj6hje6g2wfer34yfnq5tahq3q6"
TRX = "TUEZSdKsoDHQMeZwihtdoBiN46zxhGWYdH"
SUN = "TSSMHYeV2uE9qYH95DqyoCuNCzEL1NvU3S"
USDT = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
TOKEN_A = "0x" + "a" * 40
TOKEN_B = "0x" + "b" * 40
TOKEN_C = "0x" + "c" * 40


class BalancesTest(unittest.TestCase):

    def setUp(self):
        self.answers = {}
        self.asked = []
        self.replace("fetch", self.fetch)
        self.replace("PAUSE", 0)
        self.replace("listed_tokens", {})

    def replace(self, name, value):
        self.addCleanup(setattr, balances, name, getattr(balances, name))
        setattr(balances, name, value)

    def fetch(self, url, data=None):
        self.asked.append(url)
        for part, answer in self.answers.items():
            if part in url:
                return answer(data) if callable(answer) else answer
        raise ServiceError("no answer")

    def report(self, entries, prices=None, usd=Decimal(1), columns=None,
               only=None, testnets=False, page=False):
        groups, unsupported, only_testnets = balances.group_by_coin(
            entries, only, testnets)
        found = balances.price_tokens({
            key: balances.check_coin(COINS[key].services, list(
                dict.fromkeys(entry.address for entry in group)))
            for key, group in groups.items()})
        if prices is None:
            prices = {coin.price_id: Decimal(100) for coin in COINS.values()
                      if coin.price_id}
        report = balances.Report(groups, unsupported, only_testnets, found,
                                 prices, usd, "usd")
        if page:
            return balances.format_html(report, "notes", datetime.now())
        return "\n".join(balances.format_report(report, columns))

    def node(self, coin="0x0", numbers={}, platform="ethereum"):
        """Answer like a node with these token balances and decimals."""
        def word(number):
            return "%064x" % number

        def answer(data):
            if data["method"] == "eth_getBalance":
                return {"result": coin}
            call = data["params"][0]
            self.assertEqual(call["to"], balances.MULTICALL)
            raw = call["data"][10:]
            words = [raw[i:i + 64] for i in range(0, len(raw), 64)]
            # No revert if one fails, then the list of calls
            self.assertEqual([int(w, 16) for w in words[:2]], [0, 64])
            count, items = int(words[2], 16), []
            for i in range(count):
                at = 3 + int(words[3 + i], 16) // 32
                size = int(words[at + 2], 16)
                contract = "0x" + words[at][24:]
                asked = "".join(words[at + 3:])[:size * 2]
                if asked.startswith(balances.BALANCE_OF):
                    self.assertEqual(asked[8:], ETH[2:].lower().rjust(64, "0"))
                    number = numbers.get(contract, (0, 0))[0]
                else:
                    self.assertEqual(asked, balances.DECIMALS)
                    number = numbers[contract][1]
                items.append(word(0) + word(64) + word(0) if number is None
                             else word(1) + word(64) + word(32) + word(number))
            places, at = "", 32 * count
            for item in items:
                places += word(at)
                at += len(item) // 2
            return {"result": "0x" + word(32) + word(count) + places
                              + "".join(items)}

        self.answers["/coins/list"] = [
            {"id": "coin-" + contract[2], "symbol": contract[2] * 3,
             "platforms": {platform: contract.upper().replace("X", "x")}}
            for contract in [TOKEN_A, TOKEN_B, TOKEN_C]]
        self.answers["/simple/price"] = {
            "coin-a": {"usd": 2, "usd_24h_vol": 10 ** 6},
            "coin-b": {"usd": 9, "usd_24h_vol": 20}}
        return answer

    def test_finds_the_coin_of_a_note(self):
        evm = balances.EVM_NETWORKS + balances.EVM_TESTNETS
        for path, address, keys in [
                ("m/84'/0'/0'/0/0", BTC_2, ["BTC"]),
                ("m/44'/60'/0'/0/0", ETH, evm),
                ("m/44'/195'/0'/0/0", TRX, ["TRX", "SHASTA", "NILE"]),
                ("m/44'/145'/0'/0/0", BCH, ["BCH"]),
                ("m/44'/145'/0'/0/0", BTC, ["BCH"]),
                ("m/44'/1'/0'/0/0", "mkpZhYtJu2r87Js3pDiWJDmPte2NRZ8bJV",
                 ["TEST3", "TEST4", "SIGNET"]),
                ("m/44'/1'/0'/0/0", ETH, balances.EVM_TESTNETS),
                # Without a coin number, only the address tells
                ("m/0/0", BTC, ["BTC"]), ("m/0/0", ETH, evm),
                ("m/0/0", TRX, ["TRX", "SHASTA", "NILE"]),
                # Another coin, another format, a blank address or a key
                ("m/44'/5'/0'/0/0", BTC, []), ("m/44'/0'/0'/0/0", ETH, []),
                ("m/44'/194'/0'/0/0", "", []), ("m/44'/0'/0'/0/0", "../x", []),
                ("m/44'/0'/0'/0/0", "K" + "x" * 51, [])]:
            self.assertEqual(balances.find_coins(path, address), keys, address)

    def test_reads_every_service(self):
        self.answers = {
            "/address/%s/balance" % BCH: {"confirmed": 250000000},
            "/dashboards/": {"data": {
                BCH.split(":")[1]: {"address": {"balance": 250000000}}}},
            "/address/": {"chain_stats": {
                "funded_txo_sum": 300000000, "spent_txo_sum": 50000000}},
            "/addrs/": {"balance": 250000000},
            "node": {"result": hex(25 * 10 ** 17)},
            "/wallet/getaccount": {"balance": 2500000}}
        for read, address in [
                (balances.read_esplora, BTC), (balances.read_blockcypher, BTC),
                (balances.read_haskoin, BCH), (balances.read_blockchair, BCH),
                (balances.read_evm, ETH), (balances.read_tron_node, TRX)]:
            url = "node" if read is balances.read_evm else ""
            self.assertEqual(read(url, address).amount, Decimal("2.5"), read)

    def test_unknown_balance_is_never_shown_as_zero(self):
        report = self.report([Entry(ID, "m/0", BTC, "savings")])
        self.assertIn("not available", report)
        self.assertIn("INCOMPLETE", report)
        self.assertIn("BTC balance of " + BTC, report)
        self.assertRegex(report, r"BTC - Bitcoin +not available +BTC +-\n")
        self.assertIn("Total (incomplete)", report)

    def test_does_not_list_many_problems_one_by_one(self):
        report = self.report([Entry(ID, "m/%d" % i, BTC[:-1] + c, "")
                              for i, c in enumerate("abcd")])
        self.assertIn("  BTC balance of 4 addresses", report)
        self.assertNotIn("BTC balance of " + BTC[:-1], report)

    def test_says_if_some_balances_are_missing(self):
        self.answers = {BTC: {"chain_stats": {
            "funded_txo_sum": 100000000, "spent_txo_sum": 0}}}
        report = self.report([Entry(ID, "m/0", BTC, "one"),
                              Entry(ID, "m/1", BTC_2, "two")])
        self.assertRegex(report, r"BTC - Bitcoin +at least 1 +BTC +100\.00\n")

    def test_uses_another_service_if_one_fails(self):
        self.answers = {"blockstream": {"chain_stats": {
            "funded_txo_sum": 100000000, "spent_txo_sum": 0}}}
        found = balances.check_coin(COINS["BTC"].services, [BTC, BTC_2])
        self.assertEqual([b.amount for b in found.values()], [1, 1])
        self.assertEqual(sum("mempool" in url for url in self.asked), 1)
        self.answers = {"mempool": {"error": "busy"}, **self.answers}
        self.assertEqual(balances.check_coin(
            COINS["BTC"].services, [BTC])[BTC].amount, 1)

    def test_asks_only_the_own_server(self):
        found = balances.check_coin(
            [Service(balances.read_esplora, "http://localhost")], [BTC, BTC_2])
        self.assertEqual(found, {BTC: None, BTC_2: None})
        self.assertEqual(self.asked, ["http://localhost/address/" + BTC,
                                      "http://localhost/address/" + BTC_2])

    def test_counts_an_address_once(self):
        self.answers = {"mempool": {"chain_stats": {
            "funded_txo_sum": 100000000, "spent_txo_sum": 0}}}
        report = self.report([Entry(ID, "m/0", BTC, "one"),
                              Entry(OTHER_ID, "m/1", BTC, "two")])
        self.assertIn("(same address)", report)
        self.assertRegex(report, r"Total +100\.00\n?$")

    def ethplorer(self, *tokens):
        return {"ETH": {"rawBalance": "1" + "0" * 18}, "tokens": [
            {"rawBalance": raw, "tokenInfo": {
                "symbol": symbol, "decimals": decimals, "price": price}}
            for symbol, raw, decimals, price in tokens]}

    def test_counts_only_tokens_that_are_traded(self):
        self.answers = {"ethplorer": self.ethplorer(
            ("USDT", "5000000", "6", {"rate": 1, "volume24h": 10 ** 9}),
            ("RICH", "9000000", "0", {"rate": 1, "volume24h": 214}),
            ("visit\x1b[31m http://bad.example", "1", "0", False),
            ("ODD", "1", "many", {"rate": 1, "volume24h": 10 ** 9})),
            "binplorer": {"ETH": {"rawBalance": "0"}}}
        report = self.report([Entry(ID, "m/0", ETH, "defi")],
                             only=["ETH", "BSC"])
        self.assertRegex(report, r"5 +USDT +5\.00")
        self.assertIn("RICH (9,000,000.00 USD on paper)", report)
        self.assertIn("ODD", report)
        self.assertNotIn("\x1b", report)
        self.assertNotIn("bad.example", report)
        self.assertRegex(report, r"Total +105\.00\n?$")
        self.assertNotIn("INCOMPLETE", report)

    def test_web_page_shows_the_same_as_the_text(self):
        self.answers = {"ethplorer": self.ethplorer(
            ("USDT", "5000000", "6", {"rate": 1, "volume24h": 10 ** 9}),
            ("RICH", "9000000", "0", {"rate": 1, "volume24h": 214}))}
        entries = [Entry(ID, "m/0", ETH, "defi"),
                   Entry(OTHER_ID, "m/1", ETH, "again"),
                   Entry(ID, "m/44'/5'/0'/0/0", "Xdash", "other")]
        page = self.report(entries, only=["ETH"], page=True)
        for part in [">defi<", ">1 ETH<", ">100.00<", ">5 USDT<", ">5.00<",
                     ">105.00 USD<", ">Total<", ">(same address)<", ETH,
                     "RICH (9,000,000.00 USD on paper)"]:
            self.assertIn(part, page)
        self.assertNotIn("INCOMPLETE", page)
        page = self.report(entries, testnets=True, page=True)
        for part in ["Total (incomplete)", "BSC balance of " + ETH,
                     ">not available<", "Ethereum Sepolia", "Xdash"]:
            self.assertIn(part, page)
        page = self.report(entries, {}, None, only=["ETH"], page=True)
        self.assertIn(balances.NO_PRICES, page)
        self.assertIn(">- USD<", page)

    def test_web_page_is_safe_and_loads_nothing(self):
        self.answers = {"ethplorer": self.ethplorer(
            ("<img/src=x>", "5", "0", {"rate": 1, "volume24h": 10 ** 9}),
            ("<b>", "1", "0", False))}
        page = self.report([Entry(
            ID, "m/0", ETH, "<script>alert(1)</script>\" {{total}}")],
            only=["ETH"], page=True)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;&quot; {{total}}<",
                      page)
        self.assertIn("&lt;img/src=x&gt;", page)
        self.assertIn("&lt;b&gt;", page)
        self.assertEqual(page.count("<script>"), 1)
        self.assertIn("default-src 'none'", page)
        self.assertNotRegex(page, "https?:|<link|<img|<a |@import|url\\(")

    def test_says_if_tokens_are_missing(self):
        entries = [Entry(ID, "m/0", ETH, "defi")]
        self.answers = {"cloudflare": {"result": "0x0"}}
        self.assertIn("some or all ETH tokens of " + ETH,
                      self.report(entries, only=["ETH"]))
        # The token is found, but nobody knows its price
        balances.listed_tokens.clear()
        self.answers["arbitrum"] = self.node(
            numbers={TOKEN_A: (5, 0)}, platform="arbitrum-one")
        del self.answers["/simple/price"]
        report = self.report(entries, only=["ARB"])
        self.assertIn("AAA", report)
        self.assertIn("some or all ARB tokens of " + ETH, report)

    def test_asks_a_node_for_the_tokens(self):
        self.replace("MAX_CALLS", 2)
        self.answers["arbitrum"] = self.node(
            hex(10 ** 18), {TOKEN_A: (2500000, 6), TOKEN_B: (7, 0),
                            TOKEN_C: (None, 0)}, "arbitrum-one")
        entries = [Entry(ID, "m/0", ETH, "defi")]
        report = self.report(entries, only=["ARB"])
        self.assertRegex(report, r"ARB - Arbitrum One\n +1  ETH  100\.00")
        self.assertRegex(report, r"2\.5 +AAA +5\.00")
        self.assertIn("BBB (63.00 USD on paper)", report)
        self.assertNotIn("CCC", report)
        self.assertRegex(report, r"Total +105\.00\n?$")
        # A token without readable decimals must not hide the others
        self.answers["arbitrum"] = self.node(
            numbers={TOKEN_A: (5, 0), TOKEN_B: (5, None)},
            platform="arbitrum-one")
        balances.listed_tokens.clear()
        report = self.report(entries, only=["ARB"])
        self.assertRegex(report, r"5 +AAA +10\.00")
        self.assertRegex(report, r"hardly traded: BBB\n")

    def test_asks_a_node_if_ethplorer_does_not_list_all_tokens(self):
        many = [("A%d" % i, "1", "0", False) for i in range(100)]
        self.answers["ethplorer"] = self.ethplorer(*many)
        self.answers["cloudflare"] = self.node(
            hex(10 ** 18), {TOKEN_A: (5, 0)})
        entries = [Entry(ID, "m/0", ETH, "")]
        report = self.report(entries, only=["ETH"])
        self.assertRegex(report, r"5 +AAA +10\.00")
        self.assertNotIn("INCOMPLETE", report)
        # Better some tokens than none, if no node answers
        del self.answers["cloudflare"]
        report = self.report(entries, only=["ETH"])
        self.assertIn("95 more", report)
        self.assertIn("some or all ETH tokens of " + ETH, report)

    def test_ignores_contracts_that_repeat_the_coin(self):
        self.answers = {"/coins/list": [
            {"id": "pol", "symbol": "pol", "platforms": {
                "polygon-pos": "0x" + "1010".rjust(40, "0")}},
            {"id": "a", "symbol": "a", "platforms": {"polygon-pos": TOKEN_A}},
            {"id": "b", "symbol": "b", "platforms": {"": None}}]}
        self.assertEqual(list(balances.load_listed_tokens()["polygon-pos"]),
                         [TOKEN_A])

    def test_shows_only_used_networks(self):
        self.answers["plorer"] = self.ethplorer()
        self.answers["base.org"] = self.node(platform="base")
        report = self.report([Entry(ID, "m/0", ETH, "")],
                             only=["ETH", "BASE"])
        self.assertIn("Nothing on BASE - Base", report)
        self.assertNotIn("\nBASE - Base", report)
        self.assertNotIn("INCOMPLETE", report)
        # A network that did not answer may still have something
        report = self.report([Entry(ID, "m/0", ETH, "")], only=["ETH", "OP"])
        self.assertIn("OP balance of " + ETH, report)

    def test_checks_only_the_chosen_coins(self):
        entries = [Entry(ID, "m/44'/60'/0'/0/0", ETH, ""),
                   Entry(ID, "m/44'/195'/0'/0/0", TRX, ""),
                   Entry(ID, "m/84'/1'/0'/0/0", "tb1q" + "q" * 38, "")]
        for only, testnets, keys in [
                (None, False, balances.EVM_NETWORKS + ["TRX"]),
                (["ETH"], False, ["ETH"]),
                (["ETH"], True, ["ETH"] + balances.EVM_TESTNETS),
                (["NILE", "TEST4"], False, ["TEST4", "NILE"])]:
            groups, _, _ = balances.group_by_coin(entries, only, testnets)
            self.assertEqual(list(groups), keys)
        groups, _, _ = balances.group_by_coin(entries, None, True)
        self.assertEqual(set(COINS) - set(groups),
                         {"BTC", "LTC", "DOGE", "BCH"})

    def test_checks_test_networks_only_if_asked(self):
        coins = {"funded_txo_sum": 200000000, "spent_txo_sum": 0}
        self.answers = {
            "/testnet/": {"chain_stats": {**coins, "funded_txo_sum": 0}},
            "/testnet4/": {"chain_stats": coins},
            "mempool.space/api": {"chain_stats": coins}}
        entries = [Entry(ID, "m/84'/1'/0'/0/0", "tb1q" + "q" * 38, "test"),
                   Entry(ID, "m/84'/0'/0'/0/0", BTC_2, "real")]
        report = self.report(entries)
        self.assertRegex(report, r"Use --testnets to check them\n +test ")
        self.assertFalse(any("testnet" in url for url in self.asked))
        report = self.report(entries, testnets=True)
        self.assertRegex(report, r"2 +tBTC +Bitcoin Testnet4 +test ")
        self.assertRegex(report, r"not available +Bitcoin Signet +test ")
        self.assertIn("Nothing on Bitcoin Testnet3\n", report)
        self.assertNotIn("Use --testnets", report)
        # Not in the total, and not a reason to call the total incomplete
        self.assertRegex(report, r"Total +200\.00\n?$")

    def test_finds_tron_tokens_of_an_address_without_trx(self):
        self.answers = {
            "/trc20/balance": {"data": [
                {USDT: "2002000000"}, {SUN: "5000000"},
                {BTC: "7"}]},
            "/v1/accounts/": {"data": []},
            "llama": {"coins": {
                "tron:" + USDT: {
                    "symbol": "USDT", "decimals": 6, "price": 1},
                "tron:" + SUN: {
                    "symbol": "SUN", "decimals": 6, "price": 2}}},
            "/coins/list": [
                {"id": "tether", "symbol": "usdt", "platforms": {
                    "ethereum": TOKEN_A, "tron": USDT}},
                {"id": "sun", "symbol": "sun", "platforms": {"tron": SUN}}],
            "/simple/price": {
                "tether": {"usd": 1, "usd_24h_vol": 10 ** 9},
                "sun": {"usd": 2, "usd_24h_vol": 20}}}
        balance = balances.price_tokens(
            {"TRX": {TRX: balances.read_trongrid("", TRX)}})["TRX"][TRX]
        self.assertEqual(balance.amount, 0)
        self.assertEqual([tuple(token) for token in balance.tokens], [
            ("USDT", 2002, 1, True, "tether"), ("SUN", 5, 2, False, "sun")])
        self.assertTrue(balance.complete)
        self.assertFalse(any(BTC in url for url in self.asked))
        del self.answers["llama"]
        self.assertFalse(balances.read_trongrid("", TRX).complete)

    def test_shows_amounts_without_prices(self):
        self.answers = {"mempool": {"chain_stats": {
            "funded_txo_sum": 1, "spent_txo_sum": 0}}}
        report = self.report([Entry(ID, "m/0", BTC, "")], {}, None)
        self.assertIn("0.00000001  BTC  -", report)
        self.assertIn("No prices could be loaded", report)

    def test_shortens_addresses_only_if_needed(self):
        self.answers = {"mempool": {"chain_stats": {
            "funded_txo_sum": 1, "spent_txo_sum": 0}}}
        entries = [Entry(ID, "m/84'/0'/0'/0/0", BTC_2, "savings")]
        self.assertIn(BTC_2, self.report(entries, columns=120))
        report = self.report(entries, columns=80)
        self.assertNotIn(BTC_2, report)
        self.assertIn("bc1qcr8te4...306fyu", report)

    def test_converts_prices(self):
        names = [coin.price_id for coin in COINS.values() if coin.price_id]
        self.answers = {"coingecko": {
            name: {"usd": 2, "twd": 60} for name in names}}
        prices, usd = balances.load_prices("twd")
        self.assertEqual((prices["bitcoin"], usd), (60, 30))
        self.answers = {"coingecko": {"bitcoin": {"usd": 2}}}
        self.assertEqual(balances.load_prices("xyz"), ({}, None))

    def test_formats_amounts_and_wide_characters(self):
        for amount, text in [
                ("0", "0"), ("1234.5", "1,234.5"), ("100", "100"),
                ("1e-18", "<0.00000001"), ("1e30", "1" + ",000" * 10)]:
            self.assertEqual(balances.format_amount(Decimal(amount)), text)
        self.assertEqual(
            balances.format_table([["\u51b7", "a"], ["bcd", "e"]]),
            ["\u51b7   a", "bcd  e"])
        self.assertEqual(balances.shorten("\u51b7" * 5, 8), "\u51b7\u51b7...")


class FetchTest(unittest.TestCase):

    def test_waits_as_long_as_a_busy_service_asks(self):
        for asked, waits in [("60", [61]), ("1", [balances.RETRY_WAIT]),
                             ("9999", []), ("", [balances.RETRY_WAIT])]:
            error = urllib.error.HTTPError(
                "url", 429, "busy", {"Retry-After": asked}, None)
            with mock.patch("urllib.request.urlopen", side_effect=error), \
                    mock.patch("time.sleep") as sleep:
                with self.assertRaises(ServiceError):
                    balances.fetch("http://localhost")
            self.assertEqual([call.args[0] for call in sleep.mock_calls],
                             waits, asked)


class NotesTest(unittest.TestCase):

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def write(self, wallet, text):
        file = self.folder / ("address-notes-%s.txt" % wallet)
        file.write_bytes(text.encode("utf-8"))

    def run_tool(self, *arguments):
        return subprocess.run(
            [sys.executable, balances.__file__, *arguments],
            capture_output=True, text=True, timeout=20)

    def test_reads_all_wallets_or_one_and_changes_nothing(self):
        self.write(ID, "m/10\t%s\tten\nm/2\t%s\ttwo\n" % (BTC, BTC_2))
        self.write(OTHER_ID, "m/0\t%s\tother\n" % ETH)
        (self.folder / "backups").mkdir()
        (self.folder / "address-notes-copy.txt").write_text("my own text")
        before = sorted(self.folder.rglob("*"))
        self.assertEqual([e.note for e in balances.load_entries(self.folder)],
                         ["other", "two", "ten"])
        self.assertEqual(balances.load_entries(self.folder, ID[:4]), [
            Entry(ID, "m/2", BTC_2, "two"), Entry(ID, "m/10", BTC, "ten")])
        self.assertEqual(sorted(self.folder.rglob("*")), before)

    def test_reports_an_unreadable_file(self):
        self.write(ID, "text\n")
        with self.assertRaises(NotesFileError):
            balances.load_entries(self.folder)

    def test_saves_each_web_page_as_a_new_file(self):
        self.write(ID, "m/84'/0'/0'/0/0\t%s\tsavings\n" % BTC_2)

        def answer(url, data=None):
            if "/simple/price" in url:
                return {coin.price_id: {"usd": 100}
                        for coin in COINS.values() if coin.price_id}
            return {"chain_stats": {
                "funded_txo_sum": 200000000, "spent_txo_sum": 0}}

        def run(minute, *arguments):
            output = io.TextIOWrapper(io.BytesIO(), "utf-8")
            with mock.patch.object(balances, "fetch", answer), \
                    mock.patch.object(balances, "datetime") as clock, \
                    mock.patch("webbrowser.open") as browser, \
                    mock.patch("sys.argv", [
                        "", "--notes-dir", str(self.folder), *arguments]), \
                    contextlib.redirect_stdout(output):
                clock.now.return_value = datetime(2026, 12, 25, 9, minute)
                balances.main()
            output.seek(0)
            return output.read(), browser.call_args_list

        reports = self.folder / "reports"
        self.assertEqual(run(1)[1], [])
        self.assertFalse(reports.exists())
        output, opened = run(1, "--html")
        first = reports / "balances-2026-12-25-090100.html"
        self.assertIn(str(first), output)
        self.assertEqual(opened, [mock.call(first.as_uri())])
        before = first.read_bytes()
        self.assertIn(b">200.00 USD<", before)
        with self.assertRaises(SystemExit):
            run(1, "--html")
        run(2, "--html")
        self.assertEqual([file.name for file in sorted(reports.iterdir())], [
            first.name, "balances-2026-12-25-090200.html"])
        self.assertEqual(first.read_bytes(), before)

    def test_command_line(self):
        self.write(ID, "m/44'/194'/0'/0/0\t\teos\n")
        result = self.run_tool("--notes-dir", str(self.folder))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("nothing to check", result.stdout)
        missing = self.run_tool("--notes-dir", str(self.folder / "missing"))
        self.assertEqual(missing.returncode, 1)
        self.assertIn("Cannot find the notes folder", missing.stderr)
        for wrong in [["--coin", "XYZ"], ["--server", "DOGE=http://x"],
                      ["--server", "BTC=file:///x"], ["--currency", "a&b"]]:
            self.assertEqual(self.run_tool(*wrong).returncode, 2, wrong)


if __name__ == "__main__":
    unittest.main()
