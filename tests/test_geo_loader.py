"""Decoder tests use hand-built protobuf bytes plus synthetic fixtures."""

from __future__ import annotations

import unittest
from pathlib import Path

from scalvs_metatron.geo_loader import GeoDataError, GeoDataset
from tests.dat_encode import (
    encode_geoip_list,
    encode_geosite_list,
    sample_geoip,
    sample_geosite,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"

# GeoIPList { entry: GeoIP { country_code: "US", cidr: { ip: 192.0.2.0, prefix: 24 } } }
US_GEOIP = bytes.fromhex("0a0e0a02555312080a04c00002001018")
# GeoIPList { entry: GeoIP { country_code: "ZZ", cidr: 192.0.2.0/24, inverse_match: true } }
INVERSE_GEOIP = bytes.fromhex("0a100a025a5a12080a04c000020010181801")
# GeoSiteList { entry: GeoSite { country_code: "ex", domain: { type: RootDomain, value: "a.test" } } }
ROOT_GEOSITE = bytes.fromhex("0a100a026578120a08021206612e74657374")
# GeoSiteList { entry: GeoSite { country_code: "ads", domain: { value: "ads" } } }  type omitted = Plain
PLAIN_GEOSITE = bytes.fromhex("0a0c0a0361647312051203616473")


class HandBuiltProtobufTest(unittest.TestCase):
    def test_ipv4_country_lookup(self) -> None:
        dataset = GeoDataset.from_bytes(US_GEOIP, b"")
        self.assertEqual(dataset.lookup_ip("192.0.2.1"), ["US"])
        self.assertEqual(dataset.lookup_ip("192.0.2.0"), ["US"])
        self.assertEqual(dataset.lookup_ip("192.0.2.255"), ["US"])
        self.assertEqual(dataset.lookup_ip("192.0.3.1"), [])

    def test_inverse_match(self) -> None:
        dataset = GeoDataset.from_bytes(INVERSE_GEOIP, b"")
        self.assertEqual(dataset.lookup_ip("192.0.2.1"), [])
        self.assertEqual(dataset.lookup_ip("198.51.100.1"), ["ZZ"])

    def test_root_domain_lookup(self) -> None:
        dataset = GeoDataset.from_bytes(b"", ROOT_GEOSITE)
        self.assertEqual(dataset.lookup_domain("a.test"), ["ex"])
        self.assertEqual(dataset.lookup_domain("WWW.A.TEST."), ["ex"])
        self.assertEqual(dataset.lookup_domain("b.a.test"), ["ex"])
        self.assertEqual(dataset.lookup_domain("nota.test"), [])
        self.assertEqual(dataset.lookup_domain("a.test.com"), [])

    def test_plain_domain_defaults_when_type_omitted(self) -> None:
        dataset = GeoDataset.from_bytes(b"", PLAIN_GEOSITE)
        self.assertEqual(dataset.lookup_domain("xxadsyy.example"), ["ads"])
        self.assertEqual(dataset.lookup_domain("example.com"), [])

    def test_truncated_and_unknown_wire_type(self) -> None:
        with self.assertRaises(GeoDataError):
            GeoDataset.from_bytes(bytes.fromhex("0a"), b"")
        with self.assertRaises(GeoDataError):
            GeoDataset.from_bytes(bytes([0x0F]), b"")

    def test_invalid_ip(self) -> None:
        dataset = GeoDataset.from_bytes(US_GEOIP, b"")
        with self.assertRaises(GeoDataError):
            dataset.lookup_ip("not-an-ip")

    def test_invalid_ip_error_does_not_echo_value(self) -> None:
        # A URL put in the ip field by mistake can carry credentials; the
        # error (and its chained cause) must not repeat it.
        dataset = GeoDataset.from_bytes(US_GEOIP, b"")
        with self.assertRaises(GeoDataError) as caught:
            dataset.lookup_ip("https://user:hunter2@192.0.2.1/")
        self.assertNotIn("hunter2", str(caught.exception))
        self.assertIsNone(caught.exception.__cause__)
        self.assertTrue(caught.exception.__suppress_context__)

    def test_from_files_wraps_os_errors(self) -> None:
        """A dataset path that cannot be read (directory, deleted between the
        checksum and load steps) surfaces as GeoDataError, matching what the
        CLI catches, instead of a raw OSError traceback.
        """
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "geoip.dat").mkdir()  # a directory cannot be read as bytes
            # Reading a directory raises PermissionError on Windows and
            # IsADirectoryError elsewhere; both are OSError.
            with self.assertRaises(GeoDataError) as caught:
                GeoDataset.from_files(base / "geoip.dat", base / "geosite.dat")
            self.assertIn("cannot be read", str(caught.exception))
            self.assertIn("geoip.dat", str(caught.exception))


class SyntheticFixtureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.dataset = GeoDataset.from_bytes(sample_geoip(), sample_geosite())

    def test_committed_fixtures_match_the_encoder(self) -> None:
        self.assertEqual((FIXTURES / "geoip.dat").read_bytes(), sample_geoip())
        self.assertEqual((FIXTURES / "geosite.dat").read_bytes(), sample_geosite())

    def test_country_and_private_ranges(self) -> None:
        dataset = self.dataset
        self.assertEqual(dataset.lookup_ip("192.0.2.20"), ["US", "ZZ"])
        self.assertEqual(dataset.lookup_ip("198.51.100.10"), ["CN", "ZZ"])
        self.assertEqual(dataset.lookup_ip("198.51.100.200"), ["ZZ"])
        self.assertEqual(dataset.lookup_ip("10.1.2.3"), ["PRIVATE", "ZZ"])
        self.assertEqual(dataset.lookup_ip("2001:db8::1"), ["US", "ZZ"])
        self.assertEqual(dataset.lookup_ip("203.0.113.9"), ["MAP"])
        self.assertEqual(dataset.lookup_ip("::ffff:203.0.113.9"), ["MAP"])

    def test_domain_categories(self) -> None:
        dataset = self.dataset
        self.assertEqual(dataset.lookup_domain("mail.google.com"), ["google"])
        self.assertEqual(dataset.lookup_domain("notgoogle.com"), [])
        self.assertEqual(dataset.lookup_domain("ads.doubleclick.net"), ["ads"])
        self.assertEqual(dataset.lookup_domain("exact.example"), ["exact"])
        self.assertEqual(dataset.lookup_domain("www.exact.example"), [])
        self.assertEqual(dataset.lookup_domain("news.example"), ["news"])
        self.assertEqual(dataset.lookup_domain("other.news.example"), [])
        self.assertEqual(dataset.lookup_domain("www.bücher.example"), ["idn"])
        self.assertEqual(dataset.lookup_domain("www.xn--bcher-kva.example"), ["idn"])
        self.assertEqual(dataset.skipped_rules, 1)

    def test_unicode_full_stops_match_like_dots(self) -> None:
        dataset = GeoDataset.from_bytes(sample_geoip(), sample_geosite())
        for name in ("google.com", "exact.example", "b\u00fccher.example"):
            for dot in ("\u3002", "\uff0e", "\uff61"):
                for variant in (name + dot, dot + name, name.replace(".", dot)):
                    with self.subTest(variant=ascii(variant)):
                        self.assertEqual(
                            dataset.lookup_domain(variant), dataset.lookup_domain(name)
                        )
        self.assertEqual(dataset.lookup_domain("exact.example\u3002"), ["exact"])

    def test_idna_deviation_characters_are_kept(self) -> None:
        # IDNA 2003 would map "fa\u00df.de" to "fass.de", another domain.
        dataset = GeoDataset.from_bytes(
            b"",
            encode_geosite_list(
                [
                    {"code": "fass", "domains": [{"domain_type": 2, "value": "fass.de"}]},
                    {"code": "sharp", "domains": [{"domain_type": 2, "value": "xn--fa-hia.de"}]},
                    {"code": "greek", "domains": [{"domain_type": 3, "value": "\u03b5\u03bb\u03bb\u03b7\u03bd\u03b9\u03ba\u03cc\u03c2.gr"}]},
                ]
            ),
        )
        self.assertEqual(dataset.lookup_domain("www.fa\u00df.de"), ["sharp"])
        self.assertEqual(dataset.lookup_domain("FA\u1e9e.de"), ["sharp"])
        self.assertEqual(dataset.lookup_domain("\uff26\uff21\u00df.de"), ["sharp"])
        self.assertEqual(dataset.lookup_domain("fass.de"), ["fass"])
        self.assertEqual(dataset.lookup_domain("xn--qxaegecap6byf.gr"), ["greek"])
        self.assertEqual(dataset.lookup_domain("www.b\u00fccher.de"), [])

    def test_capital_sigma_maps_to_plain_sigma(self) -> None:
        # str.lower() gives a word-final capital sigma the final form, a
        # different IDNA 2008 label; UTS 46 maps it to plain sigma.
        dataset = GeoDataset.from_bytes(
            b"",
            encode_geosite_list(
                [
                    {"code": "plain", "domains": [{"domain_type": 2, "value": "\u03c3\u03b1\u03c3"}]},
                    {"code": "final", "domains": [{"domain_type": 2, "value": "\u03c3\u03b1\u03c2"}]},
                    {"code": "rule", "domains": [{"domain_type": 3, "value": "\u03a3\u03a3-1.gr"}]},
                ]
            ),
        )
        self.assertEqual(dataset.lookup_domain("example.\u03a3\u0391\u03a3"), ["plain"])
        self.assertEqual(dataset.lookup_domain("example.\u03c3\u03b1\u03c2"), ["final"])
        self.assertEqual(dataset.lookup_domain("\u03c3\u03c3-1.gr"), ["rule"])

    def test_labels_map_with_current_unicode(self) -> None:
        # Python's IDNA codec runs on Unicode 3.2: it leaves later
        # compatibility characters unmapped, lowercases Cherokee where UTS 46
        # folds it to uppercase, and keeps characters UTS 46 ignores.
        dataset = GeoDataset.from_bytes(
            b"",
            encode_geosite_list(
                [
                    {"code": "cherokee", "domains": [{"domain_type": 2, "value": "xn--58dc.com"}]},
                    {"code": "squared", "domains": [{"domain_type": 3, "value": "xn--kpu.jp"}]},
                    {"code": "plain", "domains": [{"domain_type": 3, "value": "ab.com"}]},
                    {"code": "root", "domains": [{"domain_type": 2, "value": "com"}]},
                ]
            ),
        )
        self.assertEqual(dataset.lookup_domain("\u13a0\u13a1.com"), ["cherokee", "root"])
        self.assertEqual(dataset.lookup_domain("\uab70\uab71.com"), ["cherokee", "root"])
        self.assertEqual(dataset.lookup_domain("\U0001f210.jp"), ["squared"])
        self.assertEqual(dataset.lookup_domain("a\u3164b.com"), ["plain", "root"])
        self.assertEqual(dataset.lookup_domain("a\u2062b.com"), ["plain", "root"])
        # A label made only of ignored characters is not dropped from the name.
        self.assertEqual(dataset.lookup_domain("\u3164.ab.com"), ["root"])

    def test_keyword_rules_keep_their_dots(self) -> None:
        dataset = GeoDataset.from_bytes(
            b"",
            encode_geosite_list(
                [
                    {"code": "both", "domains": [{"value": ".ads."}]},
                    {"code": "trail", "domains": [{"value": "google."}]},
                    {"code": "idn", "domains": [{"value": ".Bücher"}]},
                    {"code": "dots", "domains": [{"value": "."}]},
                ]
            ),
        )
        self.assertEqual(dataset.lookup_domain("x.ads.example.com"), ["both"])
        self.assertEqual(dataset.lookup_domain("downloads.com"), [])
        self.assertEqual(dataset.lookup_domain("google.com"), ["trail"])
        self.assertEqual(dataset.lookup_domain("mygoogle"), [])
        self.assertEqual(dataset.lookup_domain("www.bücher.example"), ["idn"])
        self.assertEqual(dataset.skipped_rules, 1)

    def test_domain_results_in_file_order(self) -> None:
        """lookup_domain returns categories in file order even when different
        rule types (plain, root, full, regex) match the same domain in a
        different bucket order, matching the documented contract.
        """
        from tests.dat_encode import encode_geosite_list

        payload = encode_geosite_list(
            [
                {"code": "A", "domains": [{"value": "xapp", "domain_type": 0}]},
                {
                    "code": "B",
                    "domains": [
                        {"value": "btest", "domain_type": 2},
                        {"value": "other.test", "domain_type": 3},
                    ],
                },
                {"code": "C", "domains": [{"value": "exact.test", "domain_type": 3}]},
                {"code": "D", "domains": [{"value": r"\.test$", "domain_type": 1}]},
            ]
        )
        dataset = GeoDataset.from_bytes(b"", payload)
        # A via plain, B via root: buckets would answer B before A if grouped
        # by rule type; file order is A then B.
        self.assertEqual(dataset.lookup_domain("www.xapp.btest"), ["A", "B"])
        # C via full, D via regex.
        self.assertEqual(dataset.lookup_domain("exact.test"), ["C", "D"])
        self.assertEqual(dataset.lookup_domain("sub.exact.test"), ["D"])

    def test_files_round_trip(self) -> None:
        loaded = GeoDataset.from_files(FIXTURES / "geoip.dat", FIXTURES / "geosite.dat")
        self.assertEqual(loaded.lookup_ip("10.9.8.7"), ["PRIVATE", "ZZ"])
        self.assertEqual(loaded.ip_entry_count, 5)
        self.assertEqual(loaded.site_entry_count, 6)

    def test_cross_bucket_and_v4_mapped_inverse(self) -> None:
        """Several prefix lengths and a v4-mapped-only inverse
        rule stay correct. This pins the narrow, medium, and wide prefix lookups
        and the cross-family inverse behavior that the committed fixtures omit.
        """
        payload = encode_geoip_list(
            [
                ("US216", [(bytes([192, 168, 0, 0]), 17)]),
                ("SW11", [(bytes([10, 0, 0, 0]), 9)]),
                ("EXACT", [(bytes([198, 51, 100, 0]), 32), (bytes([203, 0, 113, 0]), 24)]),
                (
                    "NOPE",
                    [(b"\x00" * 10 + b"\xff\xff" + bytes([203, 0, 113, 0]), 120)],
                    True,  # inverse rule, v4-mapped-only
                ),
            ]
        )
        dataset = GeoDataset.from_bytes(payload, b"")
        self.assertEqual(dataset.lookup_ip("192.168.1.5"), ["US216", "NOPE"])
        self.assertNotIn("US216", dataset.lookup_ip("192.169.0.1"))
        self.assertEqual(dataset.lookup_ip("10.20.30.40"), ["SW11", "NOPE"])
        self.assertNotIn("SW11", dataset.lookup_ip("9.255.255.255"))
        self.assertEqual(dataset.lookup_ip("198.51.100.0"), ["EXACT", "NOPE"])
        self.assertNotIn("EXACT", dataset.lookup_ip("198.51.100.7"))
        # Inside the inverse v4 range (literal and v4-mapped) -> NOPE excluded.
        self.assertEqual(dataset.lookup_ip("203.0.113.9"), ["EXACT"])
        self.assertEqual(dataset.lookup_ip("::ffff:203.0.113.9"), ["EXACT"])
        # Outside the inverse range -> NOPE matches.
        self.assertEqual(dataset.lookup_ip("200.0.0.5"), ["NOPE"])

    def test_bucket_boundary_prefixes(self) -> None:
        """Neighboring prefix lengths (16 vs 15, 8 vs 7 for IPv4, 112 vs 111
        for IPv6) match their whole network, including the first and last
        address.
        """
        payload = encode_geoip_list(
            [
                ("P16", [(bytes([100, 64, 0, 0]), 16)]),
                ("P15", [(bytes([100, 66, 0, 0]), 15)]),
                ("P8", [(bytes([198, 18, 0, 0]), 8)]),
                ("P7", [(bytes([203, 0, 0, 0]), 7)]),
                (
                    "S16",
                    [(bytes.fromhex("20010db8" + "00" * 12), 112)],
                ),
                (
                    "S15",
                    [(bytes.fromhex("20010db9" + "00" * 12), 111)],
                ),
            ]
        )
        dataset = GeoDataset.from_bytes(payload, b"")
        # /16 covers exactly one second octet.
        self.assertEqual(dataset.lookup_ip("100.64.255.254"), ["P16"])
        self.assertEqual(dataset.lookup_ip("100.65.0.1"), [])
        # /15 covers two second octets: both halves must match.
        self.assertEqual(dataset.lookup_ip("100.66.77.88"), ["P15"])
        self.assertEqual(dataset.lookup_ip("100.67.255.255"), ["P15"])
        self.assertEqual(dataset.lookup_ip("100.68.0.0"), [])
        # /8 spans the whole 198.0.0.0/8 block; anything in another octet stays out
        self.assertEqual(dataset.lookup_ip("198.19.255.255"), ["P8"])
        self.assertEqual(dataset.lookup_ip("199.0.0.0"), [])
        # /7 is wide but still bounded to two /8 blocks
        self.assertEqual(dataset.lookup_ip("203.127.0.1"), ["P7"])
        self.assertEqual(dataset.lookup_ip("202.255.255.255"), ["P7"])
        self.assertEqual(dataset.lookup_ip("204.0.0.0"), [])
        # /112 v6 goes through the keyed bucket; /111 through the wide one
        self.assertEqual(dataset.lookup_ip("2001:db8:0:0:0:0:0:1"), ["S16"])
        self.assertNotIn("S16", dataset.lookup_ip("2001:db8:0:0:0:1::"))
        self.assertEqual(dataset.lookup_ip("2001:db9::"), ["S15"])
        self.assertNotIn("S15", dataset.lookup_ip("2001:dbe::"))

    def test_ipv6_wide_and_nonmapped_inverse(self) -> None:
        """A wide IPv6 prefix (::/0) matches through the v6 wide bucket, and
        an inverse rule on a /32 still excludes addresses inside its range.
        """
        payload = encode_geoip_list(
            [
                ("V6WIDE", [(bytes(16), 0)]),  # ::/0, v6 wide bucket
                ("NO6", [(bytes.fromhex("20010db8" + "00" * 12), 32)], True),
            ]
        )
        dataset = GeoDataset.from_bytes(payload, b"")
        self.assertEqual(dataset.lookup_ip("2001::1"), ["V6WIDE", "NO6"])
        self.assertEqual(dataset.lookup_ip("2001:db9::1"), ["V6WIDE", "NO6"])
        # Inside the inverse v6 range -> NO6 excluded.
        self.assertEqual(dataset.lookup_ip("2001:db8::1"), ["V6WIDE"])
