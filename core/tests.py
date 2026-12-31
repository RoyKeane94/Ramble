import json
import os
import re
from datetime import datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpResponse
from django.middleware.security import SecurityMiddleware
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from config.settings import _admin_url
from core.blog import (
    homepage_structured_data,
    render_blog_body,
    rewrite_broken_speech_to_text_links,
)
from core.middleware import CanonicalHostRedirectMiddleware, SecurityHeadersMiddleware
from core.models import BlogPost, BlogSection, TrafficHit
from core.traffic import (
    format_ago,
    format_stay,
    live_snapshot,
    prune_traffic,
    traffic_report,
    visitor_hash,
)

User = get_user_model()


def _traffic_hit(
    client,
    *,
    path="/",
    search="",
    referrer="",
    kind="pageview",
    user_agent="Mozilla/5.0 RambleTest",
    **extra,
):
    return client.post(
        reverse("api-traffic"),
        data=json.dumps(
            {"path": path, "search": search, "referrer": referrer, "kind": kind}
        ),
        content_type="application/json",
        HTTP_USER_AGENT=user_agent,
        **extra,
    )


class AdminUrlConfigTests(SimpleTestCase):
    def test_rejects_hostname_in_admin_url(self):
        with patch.dict(os.environ, {"ADMIN_URL": "yourramble.com/admin"}):
            with self.assertRaises(ImproperlyConfigured):
                _admin_url()

    def test_rejects_absolute_url(self):
        with patch.dict(os.environ, {"ADMIN_URL": "https://yourramble.com/admin"}):
            with self.assertRaises(ImproperlyConfigured):
                _admin_url()

    def test_accepts_path_segment(self):
        with patch.dict(os.environ, {"ADMIN_URL": "secret-panel"}):
            self.assertEqual(_admin_url(), "secret-panel")



class SecurityHeaderTests(SimpleTestCase):
    def test_csp_and_permissions_policy(self):
        middleware = SecurityHeadersMiddleware(lambda _request: HttpResponse("ok"))
        response = middleware(RequestFactory().get("/"))
        csp = response["Content-Security-Policy"]
        self.assertIn("default-src 'self'", csp)
        self.assertIn("https://fonts.googleapis.com", csp)
        self.assertIn("script-src 'self' https://js.stripe.com", csp)
        self.assertNotIn("script-src 'self' 'unsafe-inline'", csp)
        self.assertIn("form-action 'self' https:", csp)
        self.assertIn("http://127.0.0.1:*", csp)
        self.assertIn("microphone=(self)", response["Permissions-Policy"])
        self.assertIn("camera=()", response["Permissions-Policy"])
        self.assertEqual(response["Cross-Origin-Resource-Policy"], "same-origin")
        self.assertEqual(
            response["Link"],
            '<https://yourramble.com/llms.txt>; rel="describedby"',
        )

    @override_settings(
        SECURE_HSTS_SECONDS=31536000,
        SECURE_HSTS_INCLUDE_SUBDOMAINS=True,
        SECURE_HSTS_PRELOAD=True,
    )
    def test_hsts_on_https(self):
        middleware = SecurityMiddleware(lambda _request: HttpResponse("ok"))
        response = middleware(RequestFactory().get("/", secure=True))
        self.assertEqual(
            response["Strict-Transport-Security"],
            "max-age=31536000; includeSubDomains; preload",
        )


class CanonicalHostRedirectTests(SimpleTestCase):
    def _middleware(self):
        return CanonicalHostRedirectMiddleware(lambda _request: HttpResponse("ok"))

    @override_settings(
        CANONICAL_HOST="yourramble.com",
        CANONICAL_REDIRECT_HOSTS=frozenset(
            {"www.yourramble.com", "ramble-production-725d.up.railway.app"}
        ),
    )
    def test_www_redirects_to_apex(self):
        request = RequestFactory().get("/login/?next=/")
        request.META["HTTP_HOST"] = "www.yourramble.com"
        response = self._middleware()(request)
        self.assertEqual(response.status_code, 301)
        self.assertEqual(response["Location"], "https://yourramble.com/login/?next=/")

    @override_settings(
        CANONICAL_HOST="yourramble.com",
        CANONICAL_REDIRECT_HOSTS=frozenset(
            {"www.yourramble.com", "ramble-production-725d.up.railway.app"}
        ),
    )
    def test_railway_host_redirects_to_apex(self):
        request = RequestFactory().get("/signup/")
        request.META["HTTP_HOST"] = "ramble-production-725d.up.railway.app"
        response = self._middleware()(request)
        self.assertEqual(response.status_code, 301)
        self.assertEqual(response["Location"], "https://yourramble.com/signup/")

    @override_settings(
        CANONICAL_HOST="yourramble.com",
        CANONICAL_REDIRECT_HOSTS=frozenset({"www.yourramble.com"}),
    )
    def test_canonical_host_passthrough(self):
        request = RequestFactory().get("/login/")
        request.META["HTTP_HOST"] = "yourramble.com"
        response = self._middleware()(request)
        self.assertEqual(response.status_code, 200)

    @override_settings(PUBLIC_BASE_URL="https://yourramble.com")
    def test_base_template_canonical_link(self):
        from django.contrib.auth.models import AnonymousUser
        from django.template.loader import render_to_string

        request = RequestFactory().get("/login/")
        request.user = AnonymousUser()
        html = render_to_string(
            "base.html",
            {"PUBLIC_BASE_URL": "https://yourramble.com"},
            request=request,
        )
        self.assertIn(
            '<link rel="canonical" href="https://yourramble.com/login/">',
            html,
        )


class WellKnownEndpointTests(TestCase):
    def test_favicon_routes_redirect_to_static(self):
        ico = self.client.get("/favicon.ico")
        self.assertEqual(ico.status_code, 301)
        self.assertTrue(ico["Location"].endswith("/static/img/favicon.ico"))

        png = self.client.get("/favicon.png")
        self.assertEqual(png.status_code, 301)
        self.assertTrue(png["Location"].endswith("/static/img/favicon-32.png"))

    def test_robots_txt_disallows_admin_and_mcp(self):
        response = self.client.get("/robots.txt")
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/plain", response["Content-Type"])
        body = response.content.decode()
        self.assertIn("Disallow: /admin/", body)
        self.assertIn("Disallow: /mcp", body)
        self.assertIn("Disallow: /oauth/", body)
        self.assertIn("Disallow: /api/", body)
        self.assertIn("Disallow: /roll/", body)
        self.assertIn("Disallow: /notes/", body)
        self.assertIn("Allow: /llms.txt", body)
        self.assertIn("Allow: /privacy/", body)
        self.assertIn("Allow: /sitemap.xml", body)
        self.assertIn("Sitemap: https://yourramble.com/sitemap.xml", body)
        self.assertIn("/llms.txt", body)
        self.assertIn("/privacy/ and /terms/", body)
        self.assertIn("Disallow: /crm/", body)
        self.assertIn("Disallow: /blog/sections/", body)
        self.assertIn("Disallow: /t/", body)
        self.assertIn("User-agent: GPTBot", body)
        self.assertNotIn("User-agent: PerplexityBot", body)
        gptbot = body.split("User-agent: GPTBot", 1)[1].split("User-agent:", 1)[0]
        self.assertIn("Disallow: /", gptbot)
        self.assertIn("Allow: /llms.txt", gptbot)
        self.assertIn("Allow: /privacy/", gptbot)
        self.assertIn("Allow: /terms/", gptbot)
        self.assertNotIn("Allow: /blog/", gptbot)

    @override_settings(ADMIN_URL="secret-panel")
    def test_robots_txt_does_not_advertise_custom_admin_url(self):
        response = self.client.get("/robots.txt")
        body = response.content.decode()
        self.assertIn("Disallow: /admin/", body)
        self.assertNotIn("secret-panel", body)

    def test_sitemap_xml(self):
        response = self.client.get("/sitemap.xml")
        self.assertEqual(response.status_code, 200)
        self.assertIn("xml", response["Content-Type"])
        body = response.content.decode()
        self.assertIn("<urlset", body)
        self.assertIn("<loc>https://yourramble.com/</loc>", body)
        self.assertIn("<loc>https://yourramble.com/privacy/</loc>", body)
        self.assertIn("<loc>https://yourramble.com/terms/</loc>", body)
        self.assertIn("<loc>https://yourramble.com/support/</loc>", body)
        self.assertIn("<loc>https://yourramble.com/blog/</loc>", body)
        self.assertIn("<loc>https://yourramble.com/signup/</loc>", body)
        self.assertIn("<loc>https://yourramble.com/estate-agents/</loc>", body)
        self.assertIn("<lastmod>", body)
        self.assertNotIn("<changefreq>", body)
        self.assertNotIn("<priority>", body)
        self.assertNotIn("/login/", body)
        self.assertNotIn("llms.txt", body)
        self.assertNotIn("http://testserver", body)

    def test_llms_txt(self):
        response = self.client.get("/llms.txt")
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/plain", response["Content-Type"])
        body = response.content.decode()
        self.assertTrue(body.startswith("# Ramble\n"))
        self.assertIn("> Easier said than typed.", body)
        self.assertIn("## How UK estate agents use Ramble", body)
        self.assertIn("second viewing at 14 Elm Road", body)
        self.assertIn("## Guides for estate agents", body)
        self.assertIn("https://yourramble.com/estate-agents/", body)
        self.assertIn(
            "https://yourramble.com/estate-agents/dictation-for-estate-agents/", body
        )
        self.assertIn("## Other professional uses", body)
        self.assertIn("## How it works", body)
        self.assertIn("£9.99 per month", body)
        self.assertIn("600 minutes of transcription per calendar month", body)
        self.assertIn("## Privacy and data", body)
        self.assertIn("encrypted at rest", body)
        self.assertIn("Data Processing Addendum", body)
        self.assertIn("EU-US Data Privacy Framework", body)
        self.assertIn("do not use your voice, recordings or notes to train AI models", body)
        self.assertIn("[Ramble](https://yourramble.com/)", body)
        self.assertIn("https://yourramble.com/privacy/", body)
        self.assertIn("https://yourramble.com/terms/", body)
        self.assertIn("https://yourramble.com/support/", body)
        self.assertIn("## Optional\n\n", body)
        self.assertIn("apps.apple.com", body)
        self.assertNotIn("http://testserver", body)

    def test_security_txt(self):
        response = self.client.get("/.well-known/security.txt")
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/plain", response["Content-Type"])
        body = response.content.decode()
        self.assertIn("Contact: https://yourramble.com/support/", body)
        self.assertIn("Expires:", body)
        self.assertIn(
            "Canonical: https://yourramble.com/.well-known/security.txt", body
        )
        self.assertIn("Policy: https://yourramble.com/privacy/", body)
        self.assertNotIn("http://testserver", body)


class TrafficRecordingTests(TestCase):
    def test_homepage_counts_once_per_visitor_per_day(self):
        ua = "Mozilla/5.0 RambleTest"
        self.assertEqual(self.client.get("/", HTTP_USER_AGENT=ua).status_code, 200)
        self.assertEqual(TrafficHit.objects.count(), 0)
        self.assertContains(self.client.get("/", HTTP_USER_AGENT=ua), "traffic.js")
        self.assertEqual(_traffic_hit(self.client, user_agent=ua).status_code, 204)
        _traffic_hit(self.client, user_agent=ua)
        hit = TrafficHit.objects.get()
        self.assertEqual(hit.path, "/")
        self.assertEqual(hit.views, 2)
        self.assertEqual(hit.referrer, "")
        self.assertIsNotNone(hit.first_seen)
        self.assertIsNotNone(hit.last_seen)
        self.assertGreaterEqual(hit.last_seen, hit.first_seen)
        self.assertNotIn("127.0.0.1", hit.visitor_hash)
        self.assertEqual(len(hit.visitor_hash), 32)

    def test_query_string_path_is_not_stored(self):
        _traffic_hit(self.client, path="/", search="?utm_source=twitter")
        hit = TrafficHit.objects.get()
        self.assertEqual(hit.path, "/")
        self.assertEqual(hit.referrer, "twitter")

    def test_utm_source_beats_referrer(self):
        _traffic_hit(
            self.client,
            search="?utm_source=Newsletter",
            referrer="https://mail.example.com/open",
        )
        self.assertEqual(TrafficHit.objects.get().referrer, "newsletter")

    def test_click_id_fallback_without_referrer(self):
        _traffic_hit(self.client, search="?gclid=abc")
        self.assertEqual(TrafficHit.objects.get().referrer, "google-ads")

    def test_external_referrer_is_hostname_only(self):
        _traffic_hit(
            self.client,
            referrer="https://www.google.com/search?q=ramble",
        )
        self.assertEqual(TrafficHit.objects.get().referrer, "google.com")

    def test_later_pages_keep_the_first_source(self):
        ua = "Mozilla/5.0 RambleTest"
        _traffic_hit(
            self.client,
            path="/",
            referrer="https://news.ycombinator.com/item?id=1",
            user_agent=ua,
        )
        _traffic_hit(
            self.client,
            path="/signup/",
            referrer="http://testserver/",
            user_agent=ua,
        )
        signup = TrafficHit.objects.get(path="/signup/")
        self.assertEqual(signup.referrer, "news.ycombinator.com")

    @override_settings(PUBLIC_BASE_URL="https://yourramble.com")
    def test_same_site_referrer_counts_as_internal(self):
        _traffic_hit(
            self.client,
            path="/signup/",
            referrer="https://yourramble.com/",
        )
        self.assertEqual(TrafficHit.objects.get().referrer, "internal")

    def test_direct_then_in_site_click_becomes_internal(self):
        ua = "Mozilla/5.0 RambleTest"
        _traffic_hit(self.client, path="/", user_agent=ua)
        _traffic_hit(
            self.client,
            path="/signup/",
            referrer="http://testserver/",
            user_agent=ua,
        )
        self.assertEqual(TrafficHit.objects.get(path="/").referrer, "")
        self.assertEqual(TrafficHit.objects.get(path="/signup/").referrer, "internal")

    def test_signed_in_public_page_still_counts(self):
        user = get_user_model().objects.create_user("member@example.com", "password12")
        self.client.force_login(user)
        response = self.client.get("/privacy/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "traffic.js")
        self.assertEqual(_traffic_hit(self.client, path="/privacy/").status_code, 204)
        self.assertEqual(TrafficHit.objects.count(), 1)

    def test_app_paths_are_ignored(self):
        _traffic_hit(self.client, path="/notes/")
        _traffic_hit(self.client, path="/kpi/")
        _traffic_hit(self.client, path="/roll/")
        _traffic_hit(self.client, path="/login/")
        _traffic_hit(self.client, path="/hello-ramble/edit/")
        self.assertEqual(TrafficHit.objects.count(), 0)

    def test_loopback_ipv4_and_ipv6_share_a_visitor(self):
        ua = "Mozilla/5.0 RambleLoopback"
        _traffic_hit(self.client, path="/", user_agent=ua, REMOTE_ADDR="127.0.0.1")
        _traffic_hit(
            self.client,
            path="/privacy/",
            referrer="http://testserver/",
            user_agent=ua,
            REMOTE_ADDR="::1",
        )
        hashes = set(TrafficHit.objects.values_list("visitor_hash", flat=True))
        self.assertEqual(len(hashes), 1)
        self.assertEqual(TrafficHit.objects.count(), 2)

    def test_bots_and_non_pages_are_ignored(self):
        _traffic_hit(
            self.client,
            user_agent="Mozilla/5.0 (compatible; Googlebot/2.1)",
        )
        _traffic_hit(self.client, path="/robots.txt")
        _traffic_hit(self.client, path="/notes/")
        _traffic_hit(
            self.client,
            HTTP_SEC_PURPOSE="prefetch",
        )
        _traffic_hit(self.client, user_agent="")
        self.assertEqual(TrafficHit.objects.count(), 0)

    def test_blog_and_celebrants_paths_count(self):
        _traffic_hit(self.client, path="/celebrants/")
        _traffic_hit(self.client, path="/a-published-post/")
        paths = set(TrafficHit.objects.values_list("path", flat=True))
        self.assertEqual(paths, {"/celebrants/", "/a-published-post/"})

    def test_recording_failure_still_returns_204(self):
        with patch("core.traffic.record_beacon", side_effect=RuntimeError("db")):
            response = _traffic_hit(self.client)
        self.assertEqual(response.status_code, 204)

    def test_hash_changes_each_day_and_hides_the_ip(self):
        day = timezone.localdate()
        first = visitor_hash("203.0.113.8", "Mozilla/5.0", day)
        nxt = visitor_hash("203.0.113.8", "Mozilla/5.0", day + timedelta(days=1))
        other = visitor_hash("203.0.113.9", "Mozilla/5.0", day)
        self.assertNotEqual(first, nxt)
        self.assertNotEqual(first, other)
        self.assertNotIn("203.0.113.8", first)

    def test_forwarded_for_uses_the_first_address(self):
        ua = "Mozilla/5.0 RambleTest"
        _traffic_hit(
            self.client,
            user_agent=ua,
            HTTP_X_FORWARDED_FOR="203.0.113.8, 10.0.0.1",
        )
        expected = visitor_hash("203.0.113.8", ua, timezone.localdate())
        self.assertEqual(TrafficHit.objects.get().visitor_hash, expected)

    def test_heartbeat_refreshes_without_extra_pageview(self):
        ua = "Mozilla/5.0 RambleLive"
        _traffic_hit(self.client, user_agent=ua)
        hit = TrafficHit.objects.get()
        self.assertEqual(hit.views, 1)
        earlier = hit.last_seen
        _traffic_hit(self.client, kind="heartbeat", user_agent=ua)
        hit.refresh_from_db()
        self.assertEqual(hit.views, 1)
        self.assertGreaterEqual(hit.last_seen, earlier)


class TrafficReportTests(TestCase):
    def test_windows_and_dashboard(self):
        today = timezone.localdate()
        now = timezone.now()
        TrafficHit.objects.create(
            day=today,
            path="/",
            referrer="google.com",
            visitor_hash="a" * 32,
            views=3,
            first_seen=now - timedelta(minutes=2),
            last_seen=now - timedelta(minutes=1),
        )
        TrafficHit.objects.create(
            day=today,
            path="/signup/",
            referrer="google.com",
            visitor_hash="a" * 32,
            views=1,
            first_seen=now,
            last_seen=now,
        )
        TrafficHit.objects.create(
            day=today - timedelta(days=10),
            path="/",
            referrer="",
            visitor_hash="b" * 32,
            views=2,
            first_seen=now - timedelta(days=10),
            last_seen=now - timedelta(days=10),
        )

        report = traffic_report(today)
        week, month = report["windows"]
        self.assertEqual(report["period"], "30")
        self.assertEqual(report["summary"]["visitors"], 2)
        self.assertEqual(report["summary"]["pageviews_label"], "6 page views")
        self.assertEqual(week["visitors"], 1)
        self.assertEqual(week["pageviews_label"], "4 page views")
        self.assertEqual(week["avg_stay_label"], "2m")
        self.assertEqual(month["visitors"], 2)
        self.assertEqual(month["pageviews_label"], "6 page views")
        self.assertEqual(month["avg_stay_label"], "1m")
        self.assertEqual(report["pages"][0]["path"], "/")
        self.assertEqual(report["pages"][0]["views"], 5)
        self.assertEqual(report["pages"][0]["visitors"], 2)
        self.assertEqual(report["pages"][0]["avg_stay_label"], "30s")
        self.assertEqual(
            report["sources"][0],
            {"label": "google.com", "views": 4, "avg_stay_label": "2m"},
        )
        self.assertEqual(
            report["sources"][1],
            {"label": "Direct", "views": 2, "avg_stay_label": "<1s"},
        )
        self.assertEqual(len(report["series"]), 30)
        self.assertEqual(report["series"][-1]["day"], today.isoformat())
        self.assertEqual(report["series"][-1]["views"], 4)
        self.assertEqual(report["series"][-1]["visitors"], 1)

        day_report = traffic_report(today, period="1")
        self.assertEqual(day_report["period"], "1")
        self.assertEqual(day_report["summary"]["pageviews_label"], "4 page views")
        self.assertEqual(len(day_report["series"]), 1)
        self.assertEqual(day_report["pages"][0]["views"], 3)

        TrafficHit.objects.create(
            day=today,
            path="/privacy/",
            referrer="internal",
            visitor_hash="c" * 32,
            views=1,
            first_seen=now,
            last_seen=now,
        )
        report = traffic_report(today)
        labels = {row["label"]: row["views"] for row in report["sources"]}
        self.assertEqual(labels["Internal"], 1)
        self.assertEqual(labels["Direct"], 2)

        get_user_model().objects.create_superuser("boss@example.com", "password12")
        self.client.force_login(get_user_model().objects.get(email="boss@example.com"))
        response = self.client.get("/kpi/")
        self.assertContains(response, "Traffic")
        self.assertContains(response, "Right now")
        self.assertContains(response, "kpi-live.js")
        self.assertContains(response, "google.com")
        self.assertContains(response, "7 page views")
        self.assertContains(response, "avg stay")
        self.assertContains(response, "Avg stay")
        self.assertContains(response, "Direct")
        self.assertContains(response, "Internal")
        self.assertContains(response, "1 day")
        self.assertContains(response, "All time")
        self.assertContains(response, "Graph")
        self.assertContains(response, "?period=7&view=table")

        live = self.client.get(reverse("api-traffic-live"))
        self.assertEqual(live.status_code, 200)
        payload = live.json()
        self.assertIn("count", payload)
        self.assertIn("viewers", payload)
        self.assertEqual(format_ago(0), "just now")
        self.assertEqual(format_ago(45), "45s ago")

        week_response = self.client.get("/kpi/?period=7")
        self.assertContains(week_response, "5 page views")
        self.assertContains(week_response, "Pages")
        self.assertNotContains(week_response, "data-traffic-graph")

        graph = self.client.get("/kpi/?period=30&view=graph")
        self.assertContains(graph, "data-traffic-graph")
        self.assertContains(graph, "id=\"traffic-series\"")
        self.assertContains(graph, "kpi-traffic.js")
        self.assertNotContains(graph, "Sources")

    def test_avg_stay_from_page_views(self):
        ua = "Mozilla/5.0 RambleStay"
        start = datetime(2026, 11, 7, 12, 0, 0, tzinfo=ZoneInfo("UTC"))
        with patch("django.utils.timezone.now") as mock_now:
            mock_now.return_value = start
            _traffic_hit(self.client, path="/", user_agent=ua)
            mock_now.return_value = start + timedelta(seconds=90)
            _traffic_hit(self.client, path="/signup/", user_agent=ua)

        home = TrafficHit.objects.get(path="/")
        self.assertEqual((home.last_seen - home.first_seen).total_seconds(), 90)

        report = traffic_report(start.date())
        self.assertEqual(report["windows"][0]["avg_stay_label"], "1m 30s")
        pages = {row["path"]: row for row in report["pages"]}
        self.assertEqual(pages["/"]["avg_stay_label"], "1m 30s")
        self.assertEqual(pages["/signup/"]["avg_stay_label"], "<1s")
        self.assertEqual(report["sources"][0]["avg_stay_label"], "1m 30s")
        self.assertEqual(format_stay(None), "-")
        self.assertEqual(format_stay(0), "<1s")
        self.assertEqual(format_stay(45), "45s")

    def test_live_snapshot_lists_recent_viewers(self):
        now = timezone.now()
        TrafficHit.objects.create(
            day=now.date(),
            path="/",
            referrer="google.com",
            visitor_hash="e" * 32,
            views=1,
            first_seen=now - timedelta(minutes=1),
            last_seen=now - timedelta(seconds=20),
        )
        TrafficHit.objects.create(
            day=now.date(),
            path="/signup/",
            referrer="",
            visitor_hash="f" * 32,
            views=1,
            first_seen=now - timedelta(minutes=10),
            last_seen=now - timedelta(minutes=10),
        )
        snap = live_snapshot(now)
        self.assertEqual(snap["count"], 1)
        self.assertEqual(snap["viewers"][0]["path"], "/")
        self.assertEqual(snap["viewers"][0]["source"], "google.com")
        self.assertEqual(snap["viewers"][0]["ago_label"], "20s ago")

    def test_prune_drops_rows_older_than_ninety_days(self):
        today = timezone.localdate()
        TrafficHit.objects.create(
            day=today - timedelta(days=91),
            path="/",
            visitor_hash="c" * 32,
            views=1,
        )
        TrafficHit.objects.create(
            day=today - timedelta(days=90),
            path="/",
            visitor_hash="d" * 32,
            views=1,
        )
        prune_traffic(today)
        self.assertEqual(list(TrafficHit.objects.values_list("visitor_hash", flat=True)), ["d" * 32])


class BlogPostTests(TestCase):
    def setUp(self):
        self.superuser = User.objects.create_superuser("boss@example.com", "password12")
        self.user = User.objects.create_user("member@example.com", "password12")
        self.published = BlogPost.objects.create(
            title="Hello Ramble",
            slug="hello-ramble",
            excerpt="A first note",
            body="First paragraph.\n\nSecond paragraph.",
            is_published=True,
            published_at=timezone.now(),
            author=self.superuser,
        )
        self.draft = BlogPost.objects.create(
            title="Secret draft",
            slug="secret-draft",
            body="Not ready yet.",
            is_published=False,
            author=self.superuser,
        )

    def test_public_list_shows_published_only(self):
        response = self.client.get(reverse("notes:blog"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Hello Ramble")
        self.assertContains(response, "A first note")
        self.assertNotContains(response, "Secret draft")
        self.assertNotContains(response, reverse("notes:blog_create"))

    def test_public_detail_and_draft_hidden(self):
        published = self.client.get(reverse("notes:blog_detail", args=["hello-ramble"]))
        self.assertEqual(published.status_code, 200)
        self.assertContains(published, "First paragraph.")
        self.assertContains(published, "Second paragraph.")
        self.assertContains(published, 'class="legal-lede"')
        self.assertContains(published, "A first note")

        draft = self.client.get(reverse("notes:blog_detail", args=["secret-draft"]))
        self.assertEqual(draft.status_code, 404)
        self.assertNotContains(published, reverse("notes:blog_delete", args=["hello-ramble"]))
        self.assertNotContains(published, "Delete")

    def test_regular_user_cannot_write(self):
        self.client.force_login(self.user)
        create = self.client.get(reverse("notes:blog_create"))
        self.assertEqual(create.status_code, 403)
        edit = self.client.get(reverse("notes:blog_edit", args=["hello-ramble"]))
        self.assertEqual(edit.status_code, 403)
        delete = self.client.post(reverse("notes:blog_delete", args=["hello-ramble"]))
        self.assertEqual(delete.status_code, 403)
        self.assertTrue(BlogPost.objects.filter(pk=self.published.pk).exists())
        listed = self.client.get(reverse("notes:blog"))
        self.assertNotContains(listed, reverse("notes:blog_create"))
        self.assertNotContains(listed, "New post")
        self.assertNotContains(listed, "Secret draft")

    def test_superuser_can_create_edit_delete(self):
        self.client.force_login(self.superuser)
        listed = self.client.get(reverse("notes:blog"))
        self.assertContains(listed, "Secret draft")
        self.assertContains(listed, reverse("notes:blog_create"))
        nav = self.client.get(reverse("notes:list"))
        self.assertContains(nav, reverse("notes:blog"))

        draft_view = self.client.get(reverse("notes:blog_detail", args=["secret-draft"]))
        self.assertEqual(draft_view.status_code, 200)
        self.assertContains(draft_view, "Draft — only you can see this")
        self.assertContains(draft_view, reverse("notes:blog_delete", args=["secret-draft"]))
        self.assertContains(draft_view, "Delete")

        published_view = self.client.get(reverse("notes:blog_detail", args=["hello-ramble"]))
        self.assertContains(published_view, reverse("notes:blog_delete", args=["hello-ramble"]))
        self.assertContains(published_view, 'data-confirm="Delete this post?"')

        get_delete = self.client.get(reverse("notes:blog_delete", args=["hello-ramble"]))
        self.assertEqual(get_delete.status_code, 405)
        self.assertTrue(BlogPost.objects.filter(pk=self.published.pk).exists())

        create = self.client.post(
            reverse("notes:blog_create"),
            {
                "title": "Why we built Ramble",
                "heading": "",
                "slug": "",
                "section": "",
                "excerpt": "The short version",
                "meta_description": "",
                "seo_notes": "",
                "body": "Because thoughts disappear.",
                "is_published": "on",
            },
        )
        self.assertEqual(create.status_code, 302)
        post = BlogPost.objects.get(slug="why-we-built-ramble")
        self.assertTrue(post.is_published)
        self.assertIsNotNone(post.published_at)
        self.assertEqual(post.author, self.superuser)
        self.assertEqual(create["Location"], post.get_absolute_url())

        edit = self.client.post(
            reverse("notes:blog_edit", args=[post.slug]),
            {
                "title": "Why we built Ramble",
                "heading": "",
                "slug": post.slug,
                "section": "",
                "excerpt": "Updated summary",
                "meta_description": "",
                "seo_notes": "",
                "body": "Because thoughts disappear fast.",
                "is_published": "on",
            },
        )
        self.assertEqual(edit.status_code, 302)
        post.refresh_from_db()
        self.assertEqual(post.excerpt, "Updated summary")
        self.assertEqual(post.body, "Because thoughts disappear fast.")

        delete = self.client.post(reverse("notes:blog_delete", args=[post.slug]))
        self.assertEqual(delete.status_code, 302)
        self.assertEqual(delete["Location"], reverse("notes:blog"))
        self.assertFalse(BlogPost.objects.filter(pk=post.pk).exists())
        listed_after = self.client.get(reverse("notes:blog"))
        self.assertContains(listed_after, "Post deleted.")

    def test_render_blog_body_subheadings_and_bold(self):
        html = render_blog_body(
            "Intro with **bold** words.\n## Pricing\nLine one\n\n### Smaller\n**Bold** [link](/privacy/)"
        )
        self.assertIn("<p>Intro with <strong>bold</strong> words.</p>", html)
        self.assertIn("<h2>Pricing</h2>", html)
        self.assertIn("<p>Line one</p>", html)
        self.assertIn("<h3>Smaller</h3>", html)
        self.assertIn("<strong>Bold</strong> <a ", html)
        self.assertIn('href="https://yourramble.com/privacy/"', html)

    def test_render_blog_body_bold_around_bare_url_does_not_leak_asterisks(self):
        html = render_blog_body("See **https://example.com/x**.")
        self.assertIn('href="https://example.com/x"', html)
        self.assertNotIn("**", html)

    def test_render_blog_body_single_hash_and_html_are_escaped(self):
        self.assertEqual(render_blog_body("# Not a subheading"), "<p># Not a subheading</p>")
        html = render_blog_body("## <script>x</script>")
        self.assertIn("<h2>&lt;script&gt;x&lt;/script&gt;</h2>", html)
        self.assertNotIn("<script>", html)

    def test_published_post_has_blog_posting_json_ld_and_byline(self):
        self.published.byline = "Tom Barratt"
        self.published.save()
        page = self.client.get(reverse("notes:blog_detail", args=["hello-ramble"]))
        self.assertContains(page, "By Tom Barratt")
        match = re.search(
            r'<script type="application/ld\+json">(.*?)</script>',
            page.content.decode(),
            re.S,
        )
        self.assertIsNotNone(match)
        data = json.loads(match.group(1))
        self.assertEqual(data["@type"], "BlogPosting")
        self.assertEqual(data["headline"], "Hello Ramble")
        self.assertEqual(data["author"], {"@type": "Person", "name": "Tom Barratt"})
        self.assertEqual(data["publisher"]["name"], "Ramble")
        self.assertEqual(data["inLanguage"], "en-GB")
        self.assertIn("datePublished", data)
        self.assertIn("dateModified", data)
        self.assertTrue(data["url"].endswith("/hello-ramble/"))

    def test_byline_defaults_to_ramble_and_json_ld_uses_publisher_as_author(self):
        page = self.client.get(reverse("notes:blog_detail", args=["hello-ramble"]))
        self.assertContains(page, "By Ramble")
        match = re.search(
            r'<script type="application/ld\+json">(.*?)</script>',
            page.content.decode(),
            re.S,
        )
        data = json.loads(match.group(1))
        self.assertEqual(data["author"]["@type"], "Organization")
        self.assertEqual(data["author"]["name"], "Ramble")

    def test_json_ld_cannot_break_out_of_script_tag(self):
        self.published.title = "</script><script>alert(1)</script>"
        self.published.heading = ""
        self.published.slug = "breakout"
        self.published.save()
        page = self.client.get(reverse("notes:blog_detail", args=["breakout"])).content.decode()
        self.assertNotIn("<script>alert(1)</script>", page)
        match = re.search(
            r'<script type="application/ld\+json">(.*?)</script>', page, re.S
        )
        data = json.loads(match.group(1))
        self.assertEqual(data["headline"], "</script><script>alert(1)</script>")

    def test_draft_page_has_no_json_ld(self):
        self.client.force_login(self.superuser)
        page = self.client.get(reverse("notes:blog_detail", args=["secret-draft"]))
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "application/ld+json")

    def test_meta_description_from_long_excerpt_is_capped(self):
        post = BlogPost.objects.create(
            title="Long excerpt",
            slug="long-excerpt",
            excerpt=("word " * 80).strip(),
            body="Body.",
            is_published=True,
            published_at=timezone.now(),
        )
        description = post.seo_description
        self.assertLessEqual(len(description), 155)
        self.assertTrue(description.endswith("…"))
        self.assertFalse(description.endswith(" …"))

    def test_detail_hides_excerpt_when_body_already_starts_with_it(self):
        opening = (
            "When a tenant says they are leaving, the call usually covers more "
            "than the leaving date."
        )
        post = BlogPost.objects.create(
            title="Tenant notice notes",
            slug="tenant-notice-notes",
            excerpt=opening,
            body=f"{opening} The landlord will then want to know what happens next.",
            is_published=True,
            published_at=timezone.now(),
            author=self.superuser,
        )
        page = self.client.get(reverse("notes:blog_detail", args=[post.slug]))
        html = page.content.decode()
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, 'class="legal-lede"')
        self.assertContains(page, opening)
        article = html.split('<div class="blog-body', 1)[1]
        self.assertEqual(article.count(opening), 1)

    def test_llms_txt_lists_main_blog_posts(self):
        llms = self.client.get("/llms.txt").content.decode()
        self.assertRegex(llms, r"- \[Hello Ramble\]\([^)]*/hello-ramble/\)")
        self.assertNotIn("secret-draft", llms)

    def test_render_blog_body_bullets_and_numbered_lists(self):
        html = render_blog_body(
            "Intro\n- one\n- **two**\n\n1. first\n2. second\n\n3. third\n\nPrice - £9.99"
        )
        self.assertIn("<p>Intro</p>", html)
        self.assertIn("<ul><li>one</li><li><strong>two</strong></li></ul>", html)
        self.assertIn("<ol><li>first</li><li>second</li></ol>", html)
        self.assertIn('<ol start="3"><li>third</li></ol>', html)
        self.assertIn("<p>Price - £9.99</p>", html)

    def test_render_blog_body_faq_items(self):
        html = render_blog_body(
            "## FAQ\nQ: How much is it?\nA: £9.99 a month.\nCancel any time.\n\n"
            "Q: Is there a trial?\nA: 7 days."
        )
        self.assertIn("<h2>FAQ</h2>", html)
        self.assertIn(
            '<div class="blog-faq"><h3>How much is it?</h3>'
            "<p>£9.99 a month.<br>Cancel any time.</p></div>",
            html,
        )
        self.assertIn(
            '<div class="blog-faq"><h3>Is there a trial?</h3><p>7 days.</p></div>',
            html,
        )
        self.assertNotIn("Q:", html)
        self.assertNotIn("A:", html)

    def test_faq_post_gets_faqpage_json_ld_with_answered_items_only(self):
        self.published.body = (
            "Intro.\n\nQ: How much is Ramble?\nA: £9.99 a month.\n\n"
            "Q: Is there a free trial?\nA: Yes, 7 days.\n\n"
            "Q: Unanswered question?"
        )
        self.published.save()
        page = self.client.get(reverse("notes:blog_detail", args=["hello-ramble"])).content.decode()
        blocks = [
            json.loads(block)
            for block in re.findall(r'<script type="application/ld\+json">(.*?)</script>', page, re.S)
        ]
        self.assertEqual([block["@type"] for block in blocks], ["BlogPosting", "FAQPage"])
        questions = blocks[1]["mainEntity"]
        self.assertEqual(
            [question["name"] for question in questions],
            ["How much is Ramble?", "Is there a free trial?"],
        )
        self.assertEqual(questions[0]["acceptedAnswer"]["text"], "£9.99 a month.")

    def test_save_draft_from_editor_stays_unpublished_and_keeps_editing(self):
        self.client.force_login(self.superuser)
        editor = self.client.get(reverse("notes:blog_create"))
        self.assertContains(editor, "Save draft")

        # Draft saves even if "Published" is ticked and the body is still empty.
        response = self.client.post(
            reverse("notes:blog_create"),
            {
                "title": "Work in progress",
                "slug": "",
                "section": "",
                "body": "",
                "is_published": "on",
                "save_draft": "1",
            },
        )
        post = BlogPost.objects.get(slug="work-in-progress")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], post.get_edit_url())
        self.assertFalse(post.is_published)
        self.assertIsNone(post.published_at)
        self.assertEqual(post.author, self.superuser)
        self.assertEqual(self.client.get("/work-in-progress/").status_code, 200)
        self.client.logout()
        self.assertEqual(self.client.get("/work-in-progress/").status_code, 404)

        # Saving again as a draft updates in place; a normal save still needs a body.
        self.client.force_login(self.superuser)
        again = self.client.post(
            post.get_edit_url(),
            {
                "title": "Work in progress",
                "slug": post.slug,
                "section": "",
                "body": "Now with words.",
                "save_draft": "1",
            },
        )
        self.assertEqual(again["Location"], post.get_edit_url())
        post.refresh_from_db()
        self.assertEqual(post.body, "Now with words.")
        self.assertFalse(post.is_published)

        post.body = ""
        post.save()
        rejected = self.client.post(
            post.get_edit_url(),
            {"title": "Work in progress", "slug": post.slug, "section": "", "body": ""},
        )
        self.assertEqual(rejected.status_code, 200)

    def test_save_draft_never_unpublishes_a_live_post(self):
        self.client.force_login(self.superuser)
        editor = self.client.get(self.published.get_edit_url())
        self.assertNotContains(editor, "Save draft")
        response = self.client.post(
            self.published.get_edit_url(),
            {
                "title": "Hello Ramble",
                "slug": "hello-ramble",
                "section": "",
                "body": "Edited.",
                "is_published": "on",
                "save_draft": "1",
            },
        )
        self.assertEqual(response["Location"], self.published.get_absolute_url())
        self.published.refresh_from_db()
        self.assertTrue(self.published.is_published)

    def test_sitemap_includes_published_posts(self):
        response = self.client.get("/sitemap.xml")
        body = response.content.decode()
        self.assertIn("/hello-ramble/", body)
        self.assertNotIn("/secret-draft/", body)
        self.assertNotIn("/blog/hello-ramble/", body)

    def test_fix_broken_speech_to_text_links_rewrites_absolute_and_relative(self):
        body = (
            "See [Speech to text that keeps your words]"
            "(https://yourramble.com/speech-to-text-that-keeps-your-words/) "
            "and also [/speech-to-text-that-keeps-your-words/]"
            "(/speech-to-text-that-keeps-your-words/)."
        )
        updated = rewrite_broken_speech_to_text_links(body)
        self.assertNotIn("speech-to-text-that-keeps-your-words", updated)
        self.assertIn("https://yourramble.com/speech-to-text-for-writers/", updated)
        self.assertIn("/speech-to-text-for-writers/", updated)
        html = render_blog_body(updated)
        self.assertIn("/speech-to-text-for-writers/", html)
        self.assertNotIn("speech-to-text-that-keeps-your-words", html)

    def test_homepage_structured_data_includes_organization_and_app(self):
        store = "https://apps.apple.com/gb/app/ramble-talk-to-text-notes/id6810091886"
        blocks = homepage_structured_data(app_store_url=store)
        types = [block["@type"] for block in blocks]
        self.assertEqual(types, ["Organization", "WebSite", "SoftwareApplication"])
        self.assertEqual(blocks[0]["sameAs"], [store])
        self.assertEqual(blocks[2]["downloadUrl"], store)

    def test_anonymous_create_redirects_to_login(self):
        response = self.client.get(reverse("notes:blog_create"))
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login/", response["Location"])

    def test_published_post_lives_at_root_slug(self):
        self.assertEqual(self.published.get_absolute_url(), "/hello-ramble/")
        response = self.client.get("/hello-ramble/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Hello Ramble")

    def test_reserved_slug_rejected(self):
        self.client.force_login(self.superuser)
        response = self.client.post(
            reverse("notes:blog_create"),
            {
                "title": "Privacy collision",
                "heading": "",
                "slug": "privacy",
                "section": "",
                "excerpt": "",
                "meta_description": "",
                "seo_notes": "",
                "body": "Should not work.",
                "is_published": "on",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "That URL is reserved")
        self.assertFalse(BlogPost.objects.filter(slug="privacy").exists())

    def test_body_renders_markdown_and_bare_links(self):
        self.published.body = (
            "Try [Ramble](https://yourramble.com/signup/) today.\n\n"
            "Or open https://yourramble.com/privacy/.\n\n"
            "Ignore [bad](javascript:alert(1)) and <script>x</script>."
        )
        self.published.save(update_fields=["body", "updated_at"])
        response = self.client.get("/hello-ramble/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'href="https://yourramble.com/signup/"')
        self.assertContains(response, ">Ramble</a>")
        self.assertContains(response, 'href="https://yourramble.com/privacy/"')
        self.assertContains(response, "[bad](javascript:alert(1))")
        self.assertContains(response, "&lt;script&gt;x&lt;/script&gt;")
        self.assertNotContains(response, 'href="javascript:')
        self.assertNotContains(response, "<script>x</script>")

    def test_render_blog_body_allows_relative_links(self):
        html = render_blog_body("See the [privacy policy](/privacy/).")
        self.assertIn('href="https://yourramble.com/privacy/"', html)
        self.assertIn(">privacy policy</a>", html)

    def test_blog_form_exposes_seo_fields(self):
        self.client.force_login(self.superuser)
        response = self.client.get(reverse("notes:blog_create"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Meta description")
        self.assertContains(response, "H1")
        self.assertContains(response, "SEO notes")
        self.assertContains(response, "Section")
        self.assertContains(response, "New section…")
        self.assertContains(response, "id_meta_description")
        self.assertContains(response, "id_new_section_name")

    def test_create_post_with_inline_new_section(self):
        self.client.force_login(self.superuser)
        create = self.client.post(
            reverse("notes:blog_create"),
            {
                "title": "Between viewings",
                "heading": "",
                "slug": "between-viewings",
                "section": "estate-agents",
                "excerpt": "",
                "meta_description": "Get notes down between viewings.",
                "seo_notes": "",
                "body": "Talk it through in the car.",
                "is_published": "on",
            },
        )
        self.assertEqual(create.status_code, 302)
        section = BlogSection.objects.get(slug="estate-agents")
        self.assertEqual(section.name, "Estate agents")
        post = BlogPost.objects.get(slug="between-viewings")
        self.assertEqual(post.section, "estate-agents")
        self.assertEqual(post.get_absolute_url(), "/estate-agents/between-viewings/")

    def test_create_post_with_inline_new_section_name(self):
        self.client.force_login(self.superuser)
        create = self.client.post(
            reverse("notes:blog_create"),
            {
                "title": "On site notes",
                "heading": "",
                "slug": "on-site-notes",
                "section": "__new__",
                "new_section_name": "Surveyors",
                "excerpt": "",
                "meta_description": "Get notes down on site.",
                "seo_notes": "",
                "body": "Talk it through on site.",
                "is_published": "on",
            },
        )
        self.assertEqual(create.status_code, 302)
        section = BlogSection.objects.get(slug="surveyors")
        self.assertEqual(section.name, "Surveyors")
        post = BlogPost.objects.get(slug="on-site-notes")
        self.assertEqual(post.section, "surveyors")
        self.assertEqual(post.get_absolute_url(), "/surveyors/on-site-notes/")

    def test_blog_index_shows_audience_sections_and_posts_do_not(self):
        BlogSection.objects.get_or_create(
            slug="celebrants",
            defaults={
                "name": "Celebrants",
                "lede": "Talk the ceremony through while it is fresh.",
            },
        )
        BlogPost.objects.create(
            title="After the family meeting",
            slug="after-the-family-meeting",
            section="celebrants",
            body="Talk it through.",
            is_published=True,
            published_at=timezone.now(),
        )
        BlogSection.objects.get_or_create(
            slug="estate-agents",
            defaults={"name": "Estate agents", "lede": ""},
        )
        BlogPost.objects.create(
            title="Dictation for estate agents",
            slug="dictation-for-estate-agents-test",
            section="estate-agents",
            body="Talk after a viewing.",
            is_published=True,
            published_at=timezone.now(),
        )
        blog = self.client.get(reverse("notes:blog"))
        self.assertContains(blog, "See how people are using it")
        self.assertContains(blog, "Celebrants")
        self.assertContains(blog, 'href="/celebrants/"')
        self.assertNotContains(
            blog, "Talk the ceremony through while it is fresh."
        )

        detail = self.client.get(self.published.get_absolute_url())
        self.assertEqual(detail.status_code, 200)
        self.assertNotContains(detail, "See how people are using it")
        self.assertNotContains(detail, 'class="blog-audience"')

        section_post = self.client.get("/celebrants/after-the-family-meeting/")
        self.assertEqual(section_post.status_code, 200)
        self.assertNotContains(section_post, "See how people are using it")
        self.assertNotContains(section_post, 'class="blog-audience"')

        section_index = self.client.get("/celebrants/")
        self.assertContains(section_index, "See how people are using it")
        self.assertContains(section_index, "Estate agents")

    def test_blog_list_paginates_all_published_posts(self):
        from core.views import BLOG_PAGE_SIZE

        BlogSection.objects.get_or_create(
            slug="celebrants",
            defaults={"name": "Celebrants", "lede": ""},
        )
        for index in range(BLOG_PAGE_SIZE):
            BlogPost.objects.create(
                title=f"Extra post {index}",
                slug=f"extra-post-{index}",
                section="celebrants" if index % 2 else "",
                body="Body.",
                is_published=True,
                published_at=timezone.now(),
            )
        page_one = self.client.get(reverse("notes:blog"))
        self.assertEqual(page_one.status_code, 200)
        self.assertEqual(len(page_one.context["posts"]), BLOG_PAGE_SIZE)
        self.assertContains(page_one, "1 of 2")
        self.assertContains(page_one, "Next")

        page_two = self.client.get(reverse("notes:blog") + "?page=2")
        self.assertEqual(page_two.status_code, 200)
        self.assertEqual(len(page_two.context["posts"]), 1)
        self.assertContains(page_two, "Hello Ramble")
        self.assertContains(page_two, "Previous")

    def test_celebrants_article_seo_via_blog_form(self):
        meta = (
            "After the family meeting, talk the ceremony through while it is fresh. "
            "Ramble tidies what you say into words you can read any time. Always your words."
        )
        self.assertLessEqual(len(meta), 155)
        self.client.force_login(self.superuser)
        create = self.client.post(
            reverse("notes:blog_create"),
            {
                "title": "After the family meeting, talk it through",
                "heading": "After the family meeting, talk it through",
                "slug": "after-the-family-meeting",
                "section": "celebrants",
                "excerpt": "",
                "meta_description": meta,
                "seo_notes": (
                    "Nearby: funeral celebrant script, talk to text notes. "
                    "No volume estimates."
                ),
                "body": "Talk it through while it is fresh.",
                "is_published": "on",
            },
        )
        self.assertEqual(create.status_code, 302)
        post = BlogPost.objects.get(slug="after-the-family-meeting")
        self.assertEqual(post.section, "celebrants")
        self.assertEqual(post.get_absolute_url(), "/celebrants/after-the-family-meeting/")
        self.assertEqual(create["Location"], post.get_absolute_url())

        detail = self.client.get(post.get_absolute_url())
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, 'lang="en-GB"', html=False)
        self.assertContains(detail, f'<meta name="description" content="{meta}"', html=False)
        self.assertContains(detail, '<h1 class="page-title">After the family meeting, talk it through</h1>', html=False)
        self.assertContains(detail, 'property="og:type" content="article"', html=False)
        self.assertContains(detail, 'property="og:locale" content="en_GB"', html=False)
        self.assertContains(detail, 'property="og:site_name" content="Ramble"', html=False)
        self.assertContains(detail, f'property="og:description" content="{meta}"', html=False)
        self.assertContains(detail, 'name="twitter:description"', html=False)
        self.assertContains(detail, "og-image.png")
        self.assertNotContains(detail, "Nearby: funeral celebrant script")

        index = self.client.get(reverse("notes:celebrants"))
        self.assertEqual(index.status_code, 200)
        self.assertContains(index, "After the family meeting, talk it through")
        self.assertContains(index, post.get_absolute_url())

        self.client.logout()
        public_blog = self.client.get(reverse("notes:blog"))
        self.assertContains(public_blog, "After the family meeting, talk it through")
        self.assertContains(public_blog, "Celebrants")

        sitemap = self.client.get("/sitemap.xml").content.decode()
        self.assertIn("/celebrants/", sitemap)
        self.assertIn("/celebrants/after-the-family-meeting/", sitemap)
        self.assertNotIn("<changefreq>", sitemap)
        self.assertNotIn("<priority>", sitemap)

        llms = self.client.get("/llms.txt").content.decode()
        self.assertIn("/celebrants/", llms)
        self.assertEqual(llms.count("/celebrants/after-the-family-meeting/"), 1)
        self.assertIn("After the family meeting, talk it through", llms)

    def test_create_section_and_assign_post(self):
        self.client.force_login(self.superuser)
        create_section = self.client.post(
            reverse("notes:section_create"),
            {
                "name": "Founders",
                "slug": "founders",
                "lede": "Notes for founders.",
                "meta_description": "Talk product ideas through. Always your words.",
                "llms_description": "Articles for founders and makers",
            },
        )
        self.assertEqual(create_section.status_code, 302)
        section = BlogSection.objects.get(slug="founders")
        self.assertEqual(section.name, "Founders")

        index = self.client.get(section.get_absolute_url())
        self.assertEqual(index.status_code, 200)
        self.assertContains(index, "Founders")
        self.assertContains(index, "Notes for founders.")

        create_post = self.client.post(
            reverse("notes:blog_create"),
            {
                "title": "Talk the pitch through",
                "heading": "Talk the pitch through",
                "slug": "talk-the-pitch-through",
                "section": "founders",
                "excerpt": "",
                "meta_description": "Capture the pitch while it is fresh.",
                "seo_notes": "",
                "body": "Say it out loud first.",
                "is_published": "on",
            },
        )
        self.assertEqual(create_post.status_code, 302)
        post = BlogPost.objects.get(slug="talk-the-pitch-through")
        self.assertEqual(post.section, "founders")
        self.assertEqual(post.get_absolute_url(), "/founders/talk-the-pitch-through/")
        self.assertEqual(create_post["Location"], post.get_absolute_url())

        detail = self.client.get(post.get_absolute_url())
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "Talk the pitch through")
        self.assertContains(detail, "← Founders")
        self.assertContains(detail, post.get_delete_url())
        self.assertContains(detail, "Delete")

        self.client.logout()
        public_blog = self.client.get(reverse("notes:blog"))
        self.assertContains(public_blog, "Talk the pitch through")
        self.assertContains(public_blog, "Founders")
        public_section = self.client.get("/founders/")
        self.assertContains(public_section, "Talk the pitch through")

        sitemap = self.client.get("/sitemap.xml").content.decode()
        self.assertIn("/founders/", sitemap)
        self.assertIn("/founders/talk-the-pitch-through/", sitemap)

        llms = self.client.get("/llms.txt").content.decode()
        self.assertIn("/founders/", llms)
        self.assertIn("Articles for founders and makers", llms)

        self.client.force_login(self.superuser)
        deleted = self.client.post(post.get_delete_url())
        self.assertEqual(deleted.status_code, 302)
        self.assertEqual(deleted["Location"], "/founders/")
        self.assertFalse(BlogPost.objects.filter(pk=post.pk).exists())
        section_after = self.client.get("/founders/")
        self.assertContains(section_after, "Post deleted.")
