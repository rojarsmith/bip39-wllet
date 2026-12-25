# Usage: python tests/test_balances.py
# The answers of the services are made up here, so nothing is sent.

import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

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


class BalancesTest(unittest.TestCase):

    def setUp(self):
        self.answers = {}
        self.asked = []
        self.replace("fetch", self.fetch)
        self.replace("PAUSE", 0)

    def replace(self, name, value):
        self.addCleanup(setattr, balances, name, getattr(balances, name))
        setattr(balances, name, value)

    def fetch(self, url, data=None):
        self.asked.append(url)
        for part, answer in self.answers.items():
            if part in url:
                return answer
        raise ServiceError("no answer")

    def report(self, entries, prices=None, usd=Decimal(1), columns=None):
        groups, unsupported = balances.group_by_coin(entries)
        found = {key: balances.check_coin(COINS[key].services, list(
            dict.fromkeys(entry.address for entry in group)))
            for key, group in groups.items()}
        if prices is None:
            prices = {coin.price_id: Decimal(100) for coin in COINS.values()
                      if coin.price_id}
        return "\n".join(balances.make_report(
            groups, unsupported, found, prices, usd, "usd", columns))

    def test_finds_the_coin_of_a_note(self):
        for path, address, keys in [
                ("m/84'/0'/0'/0/0", BTC_2, ["BTC"]),
                ("m/44'/60'/0'/0/0", ETH, ["ETH", "BSC"]),
                ("m/44'/195'/0'/0/0", TRX, ["TRX"]),
                ("m/44'/145'/0'/0/0", BCH, ["BCH"]),
                ("m/44'/145'/0'/0/0", BTC, ["BCH"]),
                ("m/44'/1'/0'/0/0", "mkpZhYtJu2r87Js3pDiWJDmPte2NRZ8bJV",
                 ["TEST3", "TEST4"]),
                # Without a coin number, only the address tells
                ("m/0/0", BTC, ["BTC"]), ("m/0/0", ETH, ["ETH", "BSC"]),
                ("m/0/0", TRX, ["TRX"]),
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
        report = self.report([Entry(ID, "m/0", ETH, "defi")])
        self.assertRegex(report, r"5 +USDT +5\.00")
        self.assertIn("RICH (9,000,000.00 USD on paper)", report)
        self.assertIn("ODD", report)
        self.assertNotIn("\x1b", report)
        self.assertNotIn("bad.example", report)
        self.assertRegex(report, r"Total +105\.00\n?$")
        self.assertNotIn("INCOMPLETE", report)

    def test_says_if_tokens_are_missing(self):
        self.answers = {"cloudflare": {"result": "0x0"},
                        "bsc-dataseed": {"result": "0x0"}}
        report = self.report([Entry(ID, "m/0", ETH, "defi")])
        self.assertIn("some or all ETH tokens of " + ETH, report)
        many = [("A%d" % i, "1", "0", False) for i in range(100)]
        self.answers = {"plorer": self.ethplorer(*many)}
        self.assertIn("INCOMPLETE", self.report([Entry(ID, "m/0", ETH, "")]))

    def test_finds_tron_tokens_of_an_address_without_trx(self):
        self.answers = {
            "/trc20/balance": {"data": [
                {balances.TRON_USDT: "2002000000"}, {SUN: "5000000"},
                {BTC: "7"}]},
            "/v1/accounts/": {"data": []},
            "llama": {"coins": {
                "tron:" + balances.TRON_USDT: {
                    "symbol": "USDT", "decimals": 6, "price": 1},
                "tron:" + SUN: {
                    "symbol": "SUN", "decimals": 6, "price": 2}}},
            "coingecko": {SUN: {"usd": 2, "usd_24h_vol": 20}}}
        balance = balances.read_trongrid("", TRX)
        self.assertEqual(balance.amount, 0)
        self.assertEqual([tuple(token) for token in balance.tokens], [
            ("USDT", 2002, 1, True), ("SUN", 5, 2, False)])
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
