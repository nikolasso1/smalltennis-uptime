from datetime import datetime, timezone
import json
from pathlib import Path
from subprocess import CompletedProcess
import unittest

from scripts import probe


NOW = datetime(2026, 12, 9, 19, 30, tzinfo=timezone.utc)  # 22:30 MSK.
PM = "/feeds/picklematch.php"
EX = "/feeds/external-events.php"


def body(provider="PickleMatch", timestamp="2026-12-09T18:05:00Z", events=None):
    return json.dumps({"version": 1, "provider": provider, "capturedAt": timestamp,
                       "events": [] if events is None else events}).encode()


class NetworkContract(unittest.TestCase):
    def run_probe(self, *, status="200", verify="0", peer="8.8.8.8", time="0.05",
                  headers="Age: 0\r\n", replacement_url=None, rc=0):
        def runner(args, **kw):
            self.assertEqual(args[:2], ["curl", "-q"])
            self.assertEqual(args[args.index("--noproxy") + 1], "*")
            self.assertEqual(args[args.index("--proto") + 1], "=https")
            self.assertEqual(args[args.index("--retry") + 1], "0")
            self.assertNotIn("--location", args)
            self.assertIn("Cache-Control: no-cache", args)
            self.assertTrue(args[-1].startswith(probe.ORIGIN + EX + "?uptime="))
            Path(args[args.index("--output") + 1]).write_bytes(b"fixture")
            Path(args[args.index("--dump-header") + 1]).write_text(headers)
            return CompletedProcess(args, rc, f"{status} {verify} {peer} {time} {replacement_url or args[-1]}".encode())
        return probe.probe(EX, runner)

    def test_exact_direct_tls(self):
        self.assertEqual(self.run_probe(), (b"fixture", None))

    def test_refuse_redirect(self):
        self.assertEqual(self.run_probe(status="302")[1], "http_302")
        self.assertEqual(self.run_probe(replacement_url="https://else.invalid/")[1], "unverified_direct_tls")

    def test_refuse_local_peer_unverified_cert_and_no_tls(self):
        for case in ({"peer": "127.0.0.1"}, {"verify": "1"}, {"time": "0"}, {"time": "NaN"}):
            self.assertEqual(self.run_probe(**case)[1], "unverified_direct_tls")

    def test_refuse_cached_response(self):
        for headers in ("Age: 1\r\n", "Age: 0011\r\n", "X-Cache: HIT\r\n", "CF-Cache-Status: HIT\r\n"):
            self.assertEqual(self.run_probe(headers=headers)[1], "response_cache_hit")

    def test_timeout_unverified_and_retry_disabled(self):
        self.assertEqual(self.run_probe(rc=28)[1], "transport_curl_28")

    def test_not_a_general_url_fetcher(self):
        with self.assertRaises(ValueError):
            probe.probe("https://else.invalid/")


class FeedDelivery(unittest.TestCase):
    def test_recent_json_is_fresh_and_not_a_post_ttl_check(self):
        record = probe.feed_status(PM, (body(), None), NOW)
        self.assertEqual((record["state"], record["missed"]), ("fresh", 0))
        self.assertEqual(record["captured_at"], "2026-12-09T18:05:00+00:00")

    def test_latest_slot_with_grace_then_warning(self):
        earlier = datetime(2026, 12, 9, 18, 44, tzinfo=timezone.utc)
        record = (body(timestamp="2026-12-09T12:05:00Z"), None)
        self.assertEqual(probe.feed_status(PM, record, earlier)["state"], "fresh")
        self.assertEqual(probe.feed_status(PM, record, NOW)["state"], "warning")

    def test_two_missed_slots_critical(self):
        record = probe.feed_status(EX, (body("ExternalEvents", "2026-12-09T06:10:00Z"), None), NOW)
        self.assertEqual((record["state"], record["missed"]), ("critical", 2))

    def test_future_wrong_provider_bad_event_and_duplicate_key(self):
        for record in (body("ExternalEvents", timestamp="2026-12-09T19:31:00Z"), body("PickleMatch"),
                       body("ExternalEvents", events=[{"startsAt": "tomorrow"}]),
                       b'{"version":1,"version":1,"provider":"ExternalEvents","capturedAt":"2026-12-09T18:05:00Z","events":[]}'):
            self.assertEqual(probe.feed_status(EX, (record, None), NOW)["state"], "invalid")

    def test_both_feeds_and_availability_independent(self):
        state = probe.evaluate({"/": (b"<html>PROpickleball", None),
                                "/deploy-version.txt": (b"0" * 40, None),
                                PM: (None, "transport_curl_28"),
                                EX: (body("ExternalEvents"), None)}, NOW)
        self.assertEqual(state["state"], "verified:unverified:fresh")
        self.assertEqual(state["feeds"]["ExternalEvents"]["events"], 0)

    def test_bad_marker_cannot_be_substituted(self):
        state = probe.evaluate({"/": (b"<html>PROpickleball", None),
                                "/deploy-version.txt": (b"<html>cached", None),
                                PM: (body(), None), EX: (body("ExternalEvents"), None)}, NOW)
        self.assertEqual(state["state"], "unverified:fresh:fresh")


if __name__ == "__main__":
    unittest.main()
