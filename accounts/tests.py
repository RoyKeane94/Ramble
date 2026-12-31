from datetime import timedelta
from types import SimpleNamespace

from unittest.mock import MagicMock, patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from rest_framework.authtoken.models import Token

from notes.models import Note

from .emails import (
    schedule_check_in_email_for_user,
    send_check_in_email,
    send_password_reset_email,
    send_welcome_email,
)
from .entitlements import expire_apple_access
from .kpi import format_duration, user_kpis
from .apple_billing import AppleTransaction, apply_apple_transaction
from .models import CrmContact, PendingSignup, ProcessedAppleNotification, ProcessedStripeEvent
from .stripe_billing import (
    TRIAL_PERIOD_DAYS,
    create_checkout_session,
    fulfill_checkout_session,
    handle_webhook_event,
)

User = get_user_model()


class AuthPageTests(TestCase):
    def test_login_autocomplete(self):
        response = self.client.get(reverse("login"))
        self.assertContains(response, 'autocomplete="username"')
        self.assertContains(response, 'autocomplete="current-password"')
        self.assertNotContains(response, 'autocomplete="off"')
        self.assertContains(response, reverse("signup"))
        self.assertContains(response, reverse("password_reset"))
        self.assertContains(response, "Forgot password?")
        self.assertContains(response, "Use the same login in the iPhone app")
        self.assertContains(response, "download-on-the-app-store.svg")
        self.assertContains(response, settings.APP_STORE_URL)

    def test_register_page_is_gone(self):
        response = self.client.get("/register/")
        self.assertEqual(response.status_code, 404)

    def test_register_api_requires_apple_payment(self):
        response = self.client.post(
            "/api/auth/register/",
            {"email": "new@example.com", "password": "password12"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("free trial", response.json()["detail"])
        self.assertFalse(User.objects.filter(email="new@example.com").exists())

    def test_signup_check_does_not_create_account(self):
        response = self.client.post(
            "/api/auth/signup-check/",
            {"email": "new@example.com", "password": "password12"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["available"])
        self.assertFalse(User.objects.filter(email="new@example.com").exists())

    def test_signup_page_shows_price(self):
        response = self.client.get(reverse("signup"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Create account")
        self.assertContains(response, "Start your 7 day free trial")
        self.assertContains(response, "By signing up, you are agreeing to our")
        self.assertContains(response, "Terms of Use")
        self.assertContains(response, reverse("notes:terms"))
        self.assertContains(response, "Secure payment with Stripe")
        self.assertContains(response, "Give your thoughts somewhere to go.")
        self.assertContains(response, "An iPhone app, plus the web.")
        self.assertContains(response, "Talk into your phone. Read it anywhere, same words.")
        self.assertContains(response, "7 days free, then £9.99 a month")
        self.assertContains(response, "Cancel any time.")
        self.assertContains(response, "Includes the free iPhone app")
        self.assertContains(response, "download-on-the-app-store.svg")
        self.assertNotContains(response, "£100 a year")


@override_settings(
    RESEND_API_KEY="re_test",
    DEFAULT_FROM_EMAIL="Tom <hello@mail.yourramble.com>",
    EMAIL_REPLY_TO="tom@yourramble.com",
    PUBLIC_BASE_URL="https://yourramble.com",
)
class PasswordResetTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("reset@example.com", "password12")

    def test_forgot_password_page(self):
        response = self.client.get(reverse("password_reset"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Forgot password")
        self.assertContains(response, "Send reset link")
        self.assertContains(response, 'autocomplete="email"')
        self.assertContains(response, reverse("login"))

    @patch("accounts.emails.resend.Emails.send")
    def test_reset_email_sent_when_account_exists(self, mock_send):
        mock_send.return_value = {"id": "email_reset"}
        response = self.client.post(
            reverse("password_reset"),
            {"email": "Reset@example.com"},
        )
        self.assertRedirects(response, reverse("password_reset_done"))
        mock_send.assert_called_once()
        payload = mock_send.call_args.args[0]
        self.assertEqual(payload["to"], ["reset@example.com"])
        self.assertEqual(payload["subject"], "Reset your Ramble password")
        self.assertIn("/forgot-password/confirm/", payload["html"])
        self.assertIn("Hello,", payload["text"])

        done = self.client.get(reverse("password_reset_done"))
        self.assertContains(done, "If an account exists for that address")

    @patch("accounts.emails.resend.Emails.send")
    def test_unknown_email_does_not_send_or_reveal_account(self, mock_send):
        response = self.client.post(
            reverse("password_reset"),
            {"email": "missing@example.com"},
        )
        self.assertRedirects(response, reverse("password_reset_done"))
        mock_send.assert_not_called()
        done = self.client.get(reverse("password_reset_done"))
        self.assertContains(done, "If an account exists for that address")

    @patch("accounts.emails.resend.Emails.send")
    def test_password_can_be_reset_from_emailed_link(self, mock_send):
        mock_send.return_value = {"id": "email_reset"}
        token, _created = Token.objects.get_or_create(user=self.user)
        uid = urlsafe_base64_encode(force_bytes(self.user.pk))
        reset_token = default_token_generator.make_token(self.user)
        confirm_url = reverse(
            "password_reset_confirm",
            kwargs={"uidb64": uid, "token": reset_token},
        )
        first = self.client.get(confirm_url)
        self.assertEqual(first.status_code, 302)
        self.assertIn("/set-password/", first["Location"])

        form_page = self.client.get(first["Location"])
        self.assertContains(form_page, "Choose a new password")
        response = self.client.post(
            first["Location"],
            {"new_password1": "new-password-99", "new_password2": "new-password-99"},
        )
        self.assertRedirects(response, reverse("password_reset_complete"))
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("new-password-99"))
        self.assertFalse(Token.objects.filter(key=token.key).exists())

        reused = self.client.get(confirm_url)
        self.assertEqual(reused.status_code, 200)
        self.assertContains(reused, "Link expired")

    def test_password_reset_complete_page(self):
        response = self.client.get(reverse("password_reset_complete"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Password updated")
        self.assertContains(response, "Take me to sign in")
        self.assertContains(response, reverse("login"))

    def test_invalid_reset_link(self):
        uid = urlsafe_base64_encode(force_bytes(self.user.pk))
        response = self.client.get(
            reverse(
                "password_reset_confirm",
                kwargs={"uidb64": uid, "token": "not-a-valid-token"},
            )
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Link expired")
        self.assertContains(response, reverse("password_reset"))

    @patch("accounts.emails.resend.Emails.send")
    def test_reset_requests_are_rate_limited(self, mock_send):
        mock_send.return_value = {"id": "email_reset"}
        for _ in range(3):
            response = self.client.post(
                reverse("password_reset"),
                {"email": "reset@example.com"},
            )
            self.assertRedirects(response, reverse("password_reset_done"))
        self.assertEqual(mock_send.call_count, 3)

        response = self.client.post(
            reverse("password_reset"),
            {"email": "reset@example.com"},
        )
        self.assertRedirects(response, reverse("password_reset_done"))
        self.assertEqual(mock_send.call_count, 3)

    @override_settings(RESEND_API_KEY="re_test")
    @patch("accounts.emails.resend.Emails.send")
    def test_send_password_reset_email_payload(self, mock_send):
        mock_send.return_value = {"id": "email_reset"}
        self.assertTrue(
            send_password_reset_email(
                email="jane.doe@example.com",
                reset_url="https://yourramble.com/forgot-password/confirm/abc/def/",
            )
        )
        payload = mock_send.call_args.args[0]
        self.assertEqual(payload["subject"], "Reset your Ramble password")
        self.assertIn("https://yourramble.com/forgot-password/confirm/abc/def/", payload["html"])
        self.assertIn("Hello,", payload["text"])
        self.assertNotIn("Hi Jane", payload["text"])


class SignupCheckoutTests(TestCase):
    @override_settings(
        STRIPE_SECRET_KEY="sk_test_x",
        STRIPE_PUBLISHABLE_KEY="pk_test_x",
        STRIPE_PRICE_ID="price_test_x",
    )
    @patch("accounts.views.create_checkout_session")
    def test_signup_embeds_stripe_checkout(self, mock_create):
        mock_create.return_value = MagicMock(
            id="cs_test_123",
            client_secret="cs_test_123_secret_abc",
        )
        response = self.client.post(
            reverse("signup"),
            {
                "email": "new@example.com",
                "password1": "password12",
                "password2": "password12",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="checkout-form"')
        self.assertContains(response, "cs_test_123_secret_abc")
        self.assertContains(response, "pk_test_x")
        self.assertContains(response, "js.stripe.com/endive/stripe.js")
        self.assertContains(response, "js/signup-checkout.js")
        pending = PendingSignup.objects.get(email="new@example.com")
        self.assertEqual(pending.stripe_checkout_session_id, "cs_test_123")
        self.assertFalse(User.objects.filter(email="new@example.com").exists())
        mock_create.assert_called_once()
        _, kwargs = mock_create.call_args
        self.assertIn("return_url", kwargs)
        self.assertIn("{CHECKOUT_SESSION_ID}", kwargs["return_url"])

    def test_signup_does_not_create_account_without_stripe(self):
        response = self.client.post(
            reverse("signup"),
            {
                "email": "new@example.com",
                "password1": "password12",
                "password2": "password12",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Payments are not available")
        self.assertFalse(User.objects.filter(email="new@example.com").exists())
        self.assertFalse(PendingSignup.objects.filter(email="new@example.com").exists())

    @override_settings(STRIPE_SECRET_KEY="sk_test_x")
    @patch("accounts.views.retrieve_checkout_session")
    def test_success_creates_account_and_logs_in(self, mock_retrieve):
        pending = PendingSignup.create_for_credentials("paid@example.com", "password12")
        mock_retrieve.return_value = {
            "id": "cs_test_paid",
            "status": "complete",
            "payment_status": "paid",
            "customer": "cus_123",
            "subscription": "sub_123",
            "metadata": {"pending_signup_id": str(pending.pk)},
            "client_reference_id": str(pending.pk),
        }
        response = self.client.get(reverse("signup_success"), {"session_id": "cs_test_paid"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "You’re in")
        self.assertContains(
            response,
            "Get the iPhone app and say it the moment it arrives",
        )
        self.assertContains(response, "Get Ramble on the App Store")
        self.assertContains(response, "Sign in on the app with paid@example.com")
        self.assertContains(
            response,
            "https://apps.apple.com/gb/app/ramble-talk-to-text-notes/id6810091886",
        )
        self.assertContains(response, "data:image/svg+xml")
        self.assertContains(response, "Claude, Grok, and GrokBot")
        self.assertContains(response, reverse("settings"))
        self.assertContains(response, "tom@yourramble.com")
        self.assertContains(response, reverse("notes:list"))
        user = User.objects.get(email="paid@example.com")
        self.assertTrue(user.check_password("password12"))
        self.assertEqual(user.stripe_customer_id, "cus_123")
        self.assertEqual(user.stripe_subscription_id, "sub_123")
        self.assertEqual(user.subscription_status, "active")
        self.assertTrue(user.account_active)
        self.assertTrue(PendingSignup.objects.get(pk=pending.pk).completed_at)
        self.assertTrue(response.wsgi_request.user.is_authenticated)


class FulfillmentTests(TestCase):
    def test_fulfill_is_idempotent(self):
        pending = PendingSignup.create_for_credentials("once@example.com", "password12")
        session = {
            "id": "cs_test_once",
            "status": "complete",
            "payment_status": "paid",
            "customer": "cus_1",
            "subscription": "sub_1",
            "metadata": {"pending_signup_id": str(pending.pk)},
        }
        first = fulfill_checkout_session(session)
        second = fulfill_checkout_session(session)
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(User.objects.filter(email="once@example.com").count(), 1)

    def test_incomplete_session_does_not_create_user(self):
        pending = PendingSignup.create_for_credentials("wait@example.com", "password12")
        session = {
            "id": "cs_test_wait",
            "status": "open",
            "payment_status": "unpaid",
            "metadata": {"pending_signup_id": str(pending.pk)},
        }
        self.assertIsNone(fulfill_checkout_session(session))
        self.assertFalse(User.objects.filter(email="wait@example.com").exists())

    def test_fulfill_trial_checkout_marks_trialing(self):
        pending = PendingSignup.create_for_credentials("trial@example.com", "password12")
        session = {
            "id": "cs_test_trial",
            "status": "complete",
            "payment_status": "no_payment_required",
            "customer": "cus_trial",
            "subscription": "sub_trial",
            "metadata": {"pending_signup_id": str(pending.pk)},
        }
        user = fulfill_checkout_session(session)
        self.assertIsNotNone(user)
        self.assertEqual(user.subscription_status, "trialing")

    @override_settings(
        STRIPE_SECRET_KEY="sk_test_x",
        STRIPE_PRICE_ID="price_test_x",
    )
    @patch("accounts.stripe_billing.stripe.checkout.Session.create")
    def test_create_checkout_session_includes_seven_day_trial(self, mock_create):
        pending = PendingSignup.create_for_credentials("trial-create@example.com", "password12")
        mock_create.return_value = MagicMock(id="cs_trial")
        create_checkout_session(
            pending=pending,
            return_url="https://example.com/signup/success/?session_id={CHECKOUT_SESSION_ID}",
        )
        _, kwargs = mock_create.call_args
        self.assertEqual(kwargs["subscription_data"]["trial_period_days"], TRIAL_PERIOD_DAYS)
        self.assertEqual(TRIAL_PERIOD_DAYS, 7)
        self.assertEqual(kwargs["payment_method_collection"], "always")

    @patch("accounts.stripe_billing.schedule_check_in_email_for_user")
    @patch("accounts.stripe_billing.send_welcome_email")
    def test_fulfill_sends_welcome_email_once(self, mock_welcome, mock_check_in):
        pending = PendingSignup.create_for_credentials("welcome@example.com", "password12")
        session = {
            "id": "cs_test_welcome",
            "status": "complete",
            "payment_status": "paid",
            "customer": "cus_welcome",
            "subscription": "sub_welcome",
            "metadata": {"pending_signup_id": str(pending.pk)},
        }
        with self.captureOnCommitCallbacks(execute=True):
            fulfill_checkout_session(session)
        mock_welcome.assert_called_once_with(email="welcome@example.com")
        mock_check_in.assert_called_once()
        self.assertEqual(mock_check_in.call_args.args[0].email, "welcome@example.com")

        with self.captureOnCommitCallbacks(execute=True):
            fulfill_checkout_session(session)
        mock_welcome.assert_called_once_with(email="welcome@example.com")
        mock_check_in.assert_called_once()


class WelcomeEmailTests(TestCase):
    @override_settings(
        RESEND_API_KEY="re_test",
        DEFAULT_FROM_EMAIL="Tom <hello@mail.yourramble.com>",
        EMAIL_REPLY_TO="tom@yourramble.com",
        PUBLIC_BASE_URL="https://yourramble.com",
        APP_STORE_URL="https://apps.apple.com/gb/app/ramble-talk-to-text-notes/id6810091886",
    )
    @patch("accounts.emails.resend.Emails.send")
    def test_send_welcome_email_payload(self, mock_send):
        mock_send.return_value = {"id": "email_test"}
        self.assertTrue(send_welcome_email(email="jane.doe@example.com"))
        mock_send.assert_called_once()
        payload = mock_send.call_args.args[0]
        self.assertEqual(payload["from"], "Tom <hello@mail.yourramble.com>")
        self.assertEqual(payload["to"], ["jane.doe@example.com"])
        self.assertEqual(payload["reply_to"], "tom@yourramble.com")
        self.assertEqual(payload["subject"], "You're in. Here's how to start")
        self.assertIn("Hello,", payload["html"])
        self.assertIn("<strong>jane.doe@example.com</strong>", payload["html"])
        self.assertIn("https://yourramble.com/settings/", payload["html"])
        self.assertIn("https://yourramble.com/privacy/", payload["html"])
        self.assertIn("Hello,", payload["text"])
        self.assertNotIn("Hi Jane", payload["html"])
        self.assertNotIn("Hi Jane", payload["text"])

    @override_settings(RESEND_API_KEY="")
    @patch("accounts.emails.resend.Emails.send")
    def test_send_welcome_email_skipped_without_key(self, mock_send):
        self.assertFalse(send_welcome_email(email="skip@example.com"))
        mock_send.assert_not_called()

    @override_settings(
        RESEND_API_KEY="re_test",
        DEFAULT_FROM_EMAIL="Tom <hello@mail.yourramble.com>",
        EMAIL_REPLY_TO="tom@yourramble.com",
        PUBLIC_BASE_URL="https://yourramble.com",
        APP_STORE_URL="https://apps.apple.com/gb/app/ramble-talk-to-text-notes/id6810091886",
    )
    @patch("accounts.emails.resend.Emails.send")
    def test_send_check_in_email_scheduled(self, mock_send):
        mock_send.return_value = {"id": "email_check_in"}
        self.assertTrue(
            send_check_in_email(
                email="jane.doe@example.com",
                scheduled_at="2026-11-20T20:00:00Z",
            )
        )
        payload = mock_send.call_args.args[0]
        self.assertEqual(payload["subject"], "Quick check-in")
        self.assertEqual(payload["scheduled_at"], "2026-11-20T20:00:00Z")
        self.assertIn("Hello,", payload["html"])
        self.assertIn("How have you found Ramble so far?", payload["text"])
        self.assertIn("next time a thought pops up", payload["text"])

    @override_settings(
        RESEND_API_KEY="re_test",
        DEFAULT_FROM_EMAIL="Tom <hello@mail.yourramble.com>",
        EMAIL_REPLY_TO="tom@yourramble.com",
        PUBLIC_BASE_URL="https://yourramble.com",
    )
    @patch("accounts.emails.resend.Emails.send")
    def test_schedule_check_in_email_for_new_user(self, mock_send):
        mock_send.return_value = {"id": "email_check_in"}
        user = User.objects.create_user("checkin@example.com", "password12")
        self.assertTrue(schedule_check_in_email_for_user(user))
        user.refresh_from_db()
        self.assertIsNotNone(user.check_in_email_scheduled_at)
        payload = mock_send.call_args.args[0]
        self.assertEqual(payload["subject"], "Quick check-in")
        self.assertIn("scheduled_at", payload)
        self.assertFalse(schedule_check_in_email_for_user(user))
        self.assertEqual(mock_send.call_count, 1)

    @override_settings(RESEND_API_KEY="re_test")
    @patch("accounts.emails.resend.Emails.send")
    def test_schedule_check_in_email_sends_immediately_when_due(self, mock_send):
        mock_send.return_value = {"id": "email_check_in"}
        user = User.objects.create_user("due@example.com", "password12")
        User.objects.filter(pk=user.pk).update(
            date_joined=timezone.now() - timedelta(days=4)
        )
        user.refresh_from_db()
        self.assertTrue(schedule_check_in_email_for_user(user))
        payload = mock_send.call_args.args[0]
        self.assertNotIn("scheduled_at", payload)


class BillingPortalTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            "portal@example.com",
            "password12",
            stripe_customer_id="cus_portal",
            subscription_status="active",
        )

    @patch("accounts.views.refresh_user_subscription", return_value=False)
    def test_settings_shows_manage_subscription(self, _refresh):
        self.client.force_login(self.user)
        response = self.client.get(reverse("settings"))
        self.assertContains(response, "Active subscription")
        self.assertContains(response, "Manage subscription")
        self.assertContains(response, reverse("billing_portal"))
        self.assertContains(
            response,
            "If you cancel, recording pauses immediately",
        )
        self.assertNotContains(response, "free trial")

    @patch("accounts.views.refresh_user_subscription", return_value=False)
    def test_settings_shows_upgrade_when_inactive(self, _refresh):
        self.user.account_active = False
        self.user.subscription_status = "canceled"
        self.user.save(update_fields=["account_active", "subscription_status"])
        self.client.force_login(self.user)
        response = self.client.get(reverse("settings"))
        self.assertContains(response, "Inactive subscription")
        self.assertContains(response, "Upgrade account")
        self.assertContains(response, 'class="nav-inactive')
        self.assertContains(response, ">Inactive</a>")
        self.assertNotContains(response, "Manage subscription")
        self.assertNotContains(response, "free trial")

    @override_settings(
        STRIPE_SECRET_KEY="sk_test_x",
        STRIPE_PORTAL_CONFIGURATION_ID="bpc_test_x",
    )
    @patch("accounts.views.create_billing_portal_session")
    def test_billing_portal_redirects(self, mock_portal):
        mock_portal.return_value = MagicMock(url="https://billing.stripe.com/session/test")
        self.client.force_login(self.user)
        response = self.client.post(reverse("billing_portal"))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "https://billing.stripe.com/session/test")
        _, kwargs = mock_portal.call_args
        self.assertEqual(kwargs["customer_id"], "cus_portal")
        self.assertTrue(kwargs["return_url"].endswith("/settings/"))


class StripeWebhookHandlerTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            "bill@example.com",
            "password12",
            stripe_customer_id="cus_bill",
            stripe_subscription_id="sub_bill",
            subscription_status="active",
        )

    def test_checkout_completed_creates_account_once(self):
        pending = PendingSignup.create_for_credentials("hook@example.com", "password12")
        event = {
            "id": "evt_checkout_1",
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": "cs_hook",
                    "status": "complete",
                    "payment_status": "paid",
                    "customer": "cus_hook",
                    "subscription": "sub_hook",
                    "metadata": {"pending_signup_id": str(pending.pk)},
                }
            },
        }
        self.assertTrue(handle_webhook_event(event))
        self.assertFalse(handle_webhook_event(event))
        self.assertEqual(User.objects.filter(email="hook@example.com").count(), 1)
        self.assertEqual(ProcessedStripeEvent.objects.filter(event_id="evt_checkout_1").count(), 1)

    def test_invoice_paid_marks_active(self):
        self.user.subscription_status = "past_due"
        self.user.save(update_fields=["subscription_status"])
        handle_webhook_event(
            {
                "id": "evt_invoice_paid",
                "type": "invoice.paid",
                "data": {
                    "object": {
                        "id": "in_1",
                        "customer": "cus_bill",
                        "subscription": "sub_bill",
                    }
                },
            }
        )
        self.user.refresh_from_db()
        self.assertEqual(self.user.subscription_status, "active")

    def test_invoice_payment_failed_marks_past_due(self):
        handle_webhook_event(
            {
                "id": "evt_invoice_fail",
                "type": "invoice.payment_failed",
                "data": {
                    "object": {
                        "id": "in_2",
                        "customer": "cus_bill",
                        "subscription": "sub_bill",
                    }
                },
            }
        )
        self.user.refresh_from_db()
        self.assertEqual(self.user.subscription_status, "past_due")

    def test_subscription_deleted_marks_account_inactive(self):
        from notes.models import Note

        Note.objects.create(user=self.user, tidied_text="keep me after cancel")
        handle_webhook_event(
            {
                "id": "evt_sub_deleted",
                "type": "customer.subscription.deleted",
                "data": {
                    "object": {
                        "id": "sub_bill",
                        "customer": "cus_bill",
                        "status": "canceled",
                    }
                },
            }
        )
        self.user.refresh_from_db()
        self.assertTrue(User.objects.filter(email="bill@example.com").exists())
        self.assertFalse(self.user.account_active)
        self.assertEqual(self.user.subscription_status, "canceled")
        self.assertEqual(self.user.stripe_subscription_id, "")
        self.assertEqual(self.user.stripe_customer_id, "cus_bill")
        self.assertEqual(Note.objects.count(), 1)

    def test_invoice_paid_reactivates_inactive_account(self):
        self.user.account_active = False
        self.user.subscription_status = "canceled"
        self.user.save(update_fields=["account_active", "subscription_status"])
        handle_webhook_event(
            {
                "id": "evt_invoice_reactivate",
                "type": "invoice.paid",
                "data": {
                    "object": {
                        "id": "in_reactivate",
                        "customer": "cus_bill",
                        "subscription": "sub_bill",
                    }
                },
            }
        )
        self.user.refresh_from_db()
        self.assertTrue(self.user.account_active)
        self.assertEqual(self.user.subscription_status, "active")

    def test_subscription_updated_cancel_at_period_end_marks_inactive(self):
        handle_webhook_event(
            {
                "id": "evt_sub_cancelling",
                "type": "customer.subscription.updated",
                "data": {
                    "object": {
                        "id": "sub_bill",
                        "customer": "cus_bill",
                        "status": "active",
                        "cancel_at_period_end": True,
                    }
                },
            }
        )
        self.user.refresh_from_db()
        self.assertEqual(self.user.subscription_status, "cancelling")
        self.assertFalse(self.user.account_active)
        self.assertTrue(User.objects.filter(email="bill@example.com").exists())

    def test_subscription_updated_trial_cancel_at_marks_inactive(self):
        """Trial cancels set cancel_at/canceled_at, not cancel_at_period_end."""
        handle_webhook_event(
            {
                "id": "evt_sub_trial_cancel",
                "type": "customer.subscription.updated",
                "data": {
                    "object": {
                        "id": "sub_bill",
                        "customer": "cus_bill",
                        "status": "trialing",
                        "cancel_at_period_end": False,
                        "canceled_at": 1794339849,
                        "cancel_at": 1794858884,
                        "cancellation_details": {"reason": "cancellation_requested"},
                    }
                },
            }
        )
        self.user.refresh_from_db()
        self.assertEqual(self.user.subscription_status, "cancelling")
        self.assertFalse(self.user.account_active)


class AuthAPIAccountActiveTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("status@example.com", "password12")

    def test_me_includes_account_active(self):
        login = self.client.post(
            "/api/auth/login/",
            {"email": self.user.email, "password": "password12"},
            content_type="application/json",
        )
        self.assertEqual(login.status_code, 200)
        self.assertTrue(login.json()["account_active"])
        token = login.json()["token"]
        response = self.client.get(
            "/api/auth/me/",
            HTTP_AUTHORIZATION=f"Token {token}",
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["account_active"])

        self.user.account_active = False
        self.user.save(update_fields=["account_active"])
        response = self.client.get(
            "/api/auth/me/",
            HTTP_AUTHORIZATION=f"Token {token}",
        )
        self.assertFalse(response.json()["account_active"])


class LoginRateLimitTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("rate@example.com", "password12")

    @override_settings(AXES_FAILURE_LIMIT=3, AXES_COOLOFF_TIME=None)
    def test_login_locks_after_repeated_failures(self):
        login_url = reverse("login")
        for _ in range(2):
            response = self.client.post(
                login_url,
                {"username": self.user.email, "password": "wrong-password"},
            )
            self.assertEqual(response.status_code, 200)

        locked = self.client.post(
            login_url,
            {"username": self.user.email, "password": "wrong-password"},
        )
        self.assertEqual(locked.status_code, 429)
        self.assertContains(locked, "Too many failed sign-in attempts", status_code=429)

    @override_settings(AXES_FAILURE_LIMIT=3, AXES_COOLOFF_TIME=None)
    def test_api_login_locks_after_repeated_failures(self):
        for _ in range(2):
            response = self.client.post(
                "/api/auth/login/",
                {"email": self.user.email, "password": "wrong-password"},
                content_type="application/json",
            )
            self.assertEqual(response.status_code, 400)

        locked = self.client.post(
            "/api/auth/login/",
            {"email": self.user.email, "password": "wrong-password"},
            content_type="application/json",
        )
        self.assertEqual(locked.status_code, 429)
        self.assertIn("Too many failed sign-in attempts", locked.json()["detail"])

    @override_settings(AXES_FAILURE_LIMIT=3, AXES_COOLOFF_TIME=None)
    def test_admin_login_locks_after_repeated_failures(self):
        login_url = f"/{settings.ADMIN_URL}/login/"
        for _ in range(2):
            response = self.client.post(
                login_url,
                {
                    "username": "rate@example.com",
                    "password": "wrong-password",
                    "next": f"/{settings.ADMIN_URL}/",
                },
            )
            self.assertEqual(response.status_code, 200)

        locked = self.client.post(
            login_url,
            {
                "username": "rate@example.com",
                "password": "wrong-password",
                "next": f"/{settings.ADMIN_URL}/",
            },
        )
        self.assertEqual(locked.status_code, 429)


class AdminLoginTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("admin@example.com", "password12")

    def test_admin_login_is_password_only(self):
        login_url = f"/{settings.ADMIN_URL}/login/"
        response = self.client.get(login_url)
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "otp_token")

        allowed = self.client.post(
            login_url,
            {
                "username": self.admin.email,
                "password": "password12",
                "next": f"/{settings.ADMIN_URL}/",
            },
        )
        self.assertEqual(allowed.status_code, 302)


class KpiDashboardTests(TestCase):
    def setUp(self):
        self.superuser = User.objects.create_superuser("boss@example.com", "password12")
        self.user = User.objects.create_user("member@example.com", "password12")
        joined = timezone.now() - timedelta(days=10)
        User.objects.filter(pk=self.user.pk).update(date_joined=joined)
        self.user.refresh_from_db()
        first = timezone.now() - timedelta(days=8)
        second = timezone.now() - timedelta(days=7)
        Note.objects.create(user=self.user, created_at=first, tidied_text="one")
        Note.objects.create(user=self.user, created_at=second, tidied_text="two")

    def test_anonymous_redirects_to_login(self):
        response = self.client.get(reverse("kpi"))
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login/", response["Location"])

    def test_regular_user_forbidden(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("kpi"))
        self.assertEqual(response.status_code, 403)

    def test_superuser_sees_table_and_nav(self):
        self.client.force_login(self.superuser)
        response = self.client.get(reverse("kpi"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "member@example.com")
        self.assertContains(response, "Signup → 1st")
        self.assertContains(response, reverse("kpi"))
        # Nav link only for superuser
        roll = self.client.get(reverse("notes:list"))
        self.assertContains(roll, reverse("kpi"))

    def test_regular_user_nav_hides_kpi(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("notes:list"))
        self.assertNotContains(response, reverse("kpi"))

    def test_user_kpis_compute_gaps(self):
        rows = {row.email: row for row in user_kpis()}
        member = rows["member@example.com"]
        self.assertEqual(member.take_count, 2)
        self.assertIsNotNone(member.signup_to_first)
        self.assertIsNotNone(member.first_to_second)
        self.assertAlmostEqual(
            member.signup_to_first.total_seconds(),
            timedelta(days=2).total_seconds(),
            delta=60,
        )
        self.assertAlmostEqual(
            member.first_to_second.total_seconds(),
            timedelta(days=1).total_seconds(),
            delta=60,
        )
        self.assertEqual(format_duration(timedelta(days=2, hours=3)), "2d 3h")
        self.assertEqual(format_duration(None), "-")


class CrmDashboardTests(TestCase):
    def setUp(self):
        self.superuser = User.objects.create_superuser("boss@example.com", "password12")
        self.user = User.objects.create_user("member@example.com", "password12")
        self.contact = CrmContact.objects.create(
            first_name="Ada",
            business_name="Analytical Engines",
            contact_type="celebrant",
            region="London",
            country="UK",
            website="https://example.com",
            email="ada@example.com",
            email_source="LinkedIn",
            personalisation_detail="Loves notebooks",
            tracking_slug="analytical-engines",
        )

    def test_anonymous_redirects_to_login(self):
        response = self.client.get(reverse("crm"))
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login/", response["Location"])

    def test_regular_user_forbidden(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("crm"))
        self.assertEqual(response.status_code, 403)

    @override_settings(
        PUBLIC_BASE_URL="https://yourramble.com",
        TRACKING_BASE_URL="https://yourramble.com",
    )
    def test_superuser_sees_table_and_nav(self):
        self.client.force_login(self.superuser)
        response = self.client.get(reverse("crm"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Analytical Engines")
        self.assertContains(response, "ada@example.com")
        self.assertContains(response, "analytical-engines")
        self.assertContains(response, "https://yourramble.com/signup/?ref=analytical-engines")
        self.assertContains(response, reverse("crm"))
        self.assertContains(response, "crm-contact-modal")
        self.assertContains(response, 'data-crm-modal-open')
        edit_page = self.client.get(reverse("crm_edit", args=[self.contact.pk]))
        self.assertContains(edit_page, 'data-crm-open="1"')
        roll = self.client.get(reverse("notes:list"))
        self.assertContains(roll, reverse("crm"))

    def test_regular_user_nav_hides_crm(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("notes:list"))
        self.assertNotContains(response, reverse("crm"))

    @override_settings(
        PUBLIC_BASE_URL="https://yourramble.com",
        TRACKING_BASE_URL="https://yourramble.com",
    )
    def test_superuser_can_add_contact(self):
        self.client.force_login(self.superuser)
        response = self.client.post(
            reverse("crm"),
            {
                "first_name": "Grace",
                "business_name": "Navy Code",
                "contact_type": "celebrant",
                "region": "NY",
                "country": "US",
                "website": "navycode.example.com",
                "email": "grace@example.com",
                "phone": "+1 212 555 0100",
                "email_source": "Conference",
                "source": "UKSOC",
                "personalisation_detail": "Built compilers",
                "notes": "Left voicemail",
                "stage": "emailed",
                "last_contacted_on": "2026-11-10",
                "last_contacted_channel": "email",
                "next_follow_up_on": "2026-11-18",
                "response": "revisit",
                "response_reason": "Ask again next quarter",
                "tracking_slug": "",
            },
        )
        self.assertEqual(response.status_code, 302)
        contact = CrmContact.objects.get(email="grace@example.com")
        self.assertEqual(contact.tracking_slug, "navy-code")
        self.assertEqual(contact.website, "https://navycode.example.com")
        self.assertEqual(contact.tracking_url, "https://yourramble.com/signup/?ref=navy-code")
        self.assertEqual(contact.phone, "+1 212 555 0100")
        self.assertEqual(contact.contact_type, "celebrant")
        self.assertEqual(contact.source, "UKSOC")
        self.assertEqual(contact.notes, "Left voicemail")
        self.assertEqual(contact.stage, "emailed")
        self.assertEqual(str(contact.last_contacted_on), "2026-11-10")
        self.assertEqual(contact.last_contacted_channel, "email")
        self.assertEqual(str(contact.next_follow_up_on), "2026-11-18")
        self.assertFalse(contact.do_not_contact)
        self.assertEqual(contact.response, "revisit")
        self.assertEqual(contact.response_reason, "Ask again next quarter")

    def test_superuser_can_edit_and_delete_contact(self):
        self.client.force_login(self.superuser)
        edit = self.client.post(
            reverse("crm_edit", args=[self.contact.pk]),
            {
                "first_name": "Ada",
                "business_name": "Analytical Engines Ltd",
                "contact_type": "celebrant",
                "region": "London",
                "country": "UK",
                "website": "https://example.com",
                "email": "ada@example.com",
                "phone": "020 7946 0958",
                "email_source": "LinkedIn",
                "source": "The Celebrant Directory",
                "personalisation_detail": "Loves notebooks",
                "notes": "Asked for a callback",
                "stage": "called",
                "last_contacted_on": "2026-11-16",
                "last_contacted_channel": "call",
                "next_follow_up_on": "2026-11-20",
                "do_not_contact": "on",
                "response": "signed_up",
                "response_reason": "Started trial",
                "tracking_slug": "analytical-engines",
            },
        )
        self.assertEqual(edit.status_code, 302)
        self.contact.refresh_from_db()
        self.assertEqual(self.contact.business_name, "Analytical Engines Ltd")
        self.assertEqual(self.contact.phone, "020 7946 0958")
        self.assertEqual(self.contact.source, "The Celebrant Directory")
        self.assertEqual(self.contact.notes, "Asked for a callback")
        self.assertEqual(self.contact.stage, "called")
        self.assertEqual(str(self.contact.last_contacted_on), "2026-11-16")
        self.assertEqual(self.contact.last_contacted_channel, "call")
        self.assertEqual(str(self.contact.next_follow_up_on), "2026-11-20")
        self.assertTrue(self.contact.do_not_contact)
        self.assertEqual(self.contact.response, "signed_up")
        self.assertEqual(self.contact.response_reason, "Started trial")
        listed = self.client.get(reverse("crm"))
        self.assertNotContains(listed, "See more")
        self.assertContains(listed, 'data-crm-more-open')
        self.assertContains(listed, "crm-name-more")
        self.assertContains(listed, "crm-mobile-list")
        self.assertContains(listed, "crm-mobile-card")
        self.assertContains(listed, "Log call")
        self.assertContains(listed, reverse("crm_log_call", args=[self.contact.pk]))
        self.assertContains(listed, "Signed up")
        self.assertContains(listed, "Started trial")
        self.assertContains(listed, "Asked for a callback")
        self.assertContains(listed, "The Celebrant Directory")
        self.assertNotContains(listed, "<th>Response</th>")
        self.assertNotContains(listed, "<th>Tracking slug</th>")
        self.assertNotContains(listed, "<th>Website</th>")
        self.assertNotContains(listed, "<th>Personalisation</th>")
        self.assertNotContains(listed, "<th>More</th>")
        self.assertContains(listed, 'data-crm-more-email="ada@example.com"')
        self.assertContains(listed, "Loves notebooks")

        delete = self.client.post(reverse("crm_delete", args=[self.contact.pk]))
        self.assertEqual(delete.status_code, 302)
        self.assertFalse(CrmContact.objects.filter(pk=self.contact.pk).exists())

    def test_superuser_can_inline_update_contact_field(self):
        self.client.force_login(self.superuser)
        listed = self.client.get(reverse("crm"))
        self.assertContains(listed, "data-crm-inline")
        self.assertContains(listed, "crm-inline-edit.js")
        self.assertContains(listed, 'data-crm-field="notes"')
        self.assertContains(listed, reverse("crm_field_update", args=[self.contact.pk]))

        response = self.client.post(
            reverse("crm_field_update", args=[self.contact.pk]),
            data='{"field": "notes", "value": "Left a voicemail"}',
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {
            "ok": True,
            "field": "notes",
            "value": "Left a voicemail",
        })
        self.contact.refresh_from_db()
        self.assertEqual(self.contact.notes, "Left a voicemail")

        region = self.client.post(
            reverse("crm_field_update", args=[self.contact.pk]),
            data='{"field": "region", "value": "Manchester"}',
            content_type="application/json",
        )
        self.assertEqual(region.status_code, 200)
        self.contact.refresh_from_db()
        self.assertEqual(self.contact.region, "Manchester")

        hidden_field = self.client.post(
            reverse("crm_field_update", args=[self.contact.pk]),
            data='{"field": "email", "value": "ada@analytical.example"}',
            content_type="application/json",
        )
        self.assertEqual(hidden_field.status_code, 400)
        self.assertFalse(hidden_field.json()["ok"])

        forbidden_field = self.client.post(
            reverse("crm_field_update", args=[self.contact.pk]),
            data='{"field": "tracking_slug", "value": "hacked"}',
            content_type="application/json",
        )
        self.assertEqual(forbidden_field.status_code, 400)

    def test_crm_paginates_contacts(self):
        from accounts.views import CRM_PAGE_SIZE

        self.client.force_login(self.superuser)
        for index in range(CRM_PAGE_SIZE):
            CrmContact.objects.create(
                first_name=f"Lead {index}",
                business_name=f"Biz {index:03d}",
                contact_type="celebrant",
                tracking_slug=f"biz-{index:03d}",
            )
        page_one = self.client.get(reverse("crm"))
        self.assertEqual(page_one.status_code, 200)
        self.assertEqual(len(page_one.context["contacts"]), CRM_PAGE_SIZE)
        self.assertContains(page_one, "1 of 2")
        self.assertContains(page_one, "?page=2")
        self.assertContains(page_one, f"{CRM_PAGE_SIZE + 1} contacts")
        self.assertNotContains(page_one, ">Contacts</h2>")

        page_two = self.client.get(reverse("crm"), {"page": 2})
        self.assertEqual(page_two.status_code, 200)
        self.assertEqual(len(page_two.context["contacts"]), 1)
        self.assertContains(page_two, "Biz 049")
        self.assertContains(page_two, "2 of 2")
        self.assertContains(page_one, "Analytical Engines")

    def test_crm_field_update_contact_type(self):
        self.client.force_login(self.superuser)
        self.client.post(
            reverse("crm_type_create"),
            {"label": "Planner"},
        )
        response = self.client.post(
            reverse("crm_field_update", args=[self.contact.pk]),
            data='{"field": "contact_type", "value": "planner"}',
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.contact.refresh_from_db()
        self.assertEqual(self.contact.contact_type, "planner")

    def test_crm_create_contact_type(self):
        self.client.force_login(self.superuser)
        response = self.client.post(
            reverse("crm_type_create"),
            {"label": "Estate agent"},
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["slug"], "estate-agent")
        self.assertEqual(payload["label"], "Estate agent")

        page = self.client.get(reverse("crm"))
        self.assertContains(page, "Estate agent")
        self.assertContains(page, 'value="estate-agent"')

    def test_crm_filters_by_type(self):
        self.client.force_login(self.superuser)
        CrmContact.objects.create(
            first_name="Sam",
            business_name="No Type Co",
            tracking_slug="no-type-co",
        )
        filtered = self.client.get(reverse("crm"), {"type": "celebrant"})
        self.assertEqual(filtered.status_code, 200)
        self.assertContains(filtered, "Analytical Engines")
        self.assertNotContains(filtered, "No Type Co")
        self.assertEqual(filtered.context["crm_type_filter"], "celebrant")
        self.assertContains(filtered, 'name="type"')
        self.assertContains(filtered, "crm-filter-select")
        self.assertContains(filtered, "crm-heading-actions")
        self.assertContains(filtered, "data-crm-filter-form")
        self.assertNotContains(filtered, "onchange=")

    def test_crm_log_call_updates_contact(self):
        self.client.force_login(self.superuser)
        self.contact.stage = "not_contacted"
        self.contact.last_contacted_on = None
        self.contact.last_contacted_channel = ""
        self.contact.save(
            update_fields=["stage", "last_contacted_on", "last_contacted_channel"]
        )
        response = self.client.post(
            reverse("crm_log_call", args=[self.contact.pk]),
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.contact.refresh_from_db()
        self.assertEqual(self.contact.stage, "called")
        self.assertEqual(self.contact.last_contacted_channel, "call")
        self.assertEqual(self.contact.last_contacted_on, timezone.localdate())

    def test_crm_toggle_star(self):
        self.client.force_login(self.superuser)
        self.assertFalse(self.contact.starred)
        listed = self.client.get(reverse("crm"))
        self.assertContains(listed, reverse("crm_toggle_star", args=[self.contact.pk]))
        self.assertContains(listed, 'data-crm-star')
        self.assertNotContains(listed, 'crm-mobile-star')

        star = self.client.post(
            reverse("crm_toggle_star", args=[self.contact.pk]),
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(star.status_code, 200)
        payload = star.json()
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["starred"])
        self.contact.refresh_from_db()
        self.assertTrue(self.contact.starred)

        starred_list = self.client.get(reverse("crm"))
        self.assertContains(starred_list, 'crm-mobile-star')
        self.assertContains(starred_list, "aria-label=\"Unstar\"")

        other = CrmContact.objects.create(
            first_name="Zoe",
            business_name="Zebra First Without Star",
            tracking_slug="zebra-first-without-star",
        )
        ordered = list(self.client.get(reverse("crm")).context["contacts"])
        self.assertEqual(ordered[0].pk, self.contact.pk)
        self.assertTrue(any(c.pk == other.pk for c in ordered))

        unstar = self.client.post(
            reverse("crm_toggle_star", args=[self.contact.pk]),
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(unstar.status_code, 200)
        self.assertFalse(unstar.json()["starred"])
        self.contact.refresh_from_db()
        self.assertFalse(self.contact.starred)

    def test_crm_filters_by_call_status(self):
        self.client.force_login(self.superuser)
        self.contact.last_contacted_channel = "call"
        self.contact.save(update_fields=["last_contacted_channel"])
        CrmContact.objects.create(
            first_name="Sam",
            business_name="Email Only Co",
            tracking_slug="email-only-co",
            last_contacted_channel="email",
        )
        called = self.client.get(reverse("crm"), {"call": "called"})
        self.assertEqual(called.status_code, 200)
        self.assertEqual(called.context["crm_call_filter"], "called")
        self.assertContains(called, "Analytical Engines")
        self.assertNotContains(called, "Email Only Co")
        self.assertContains(called, 'name="call"')
        self.assertContains(called, "Any call status")

        not_called = self.client.get(reverse("crm"), {"call": "not_called"})
        self.assertEqual(not_called.status_code, 200)
        self.assertContains(not_called, "Email Only Co")
        self.assertNotContains(not_called, "Analytical Engines")

    @override_settings(
        PUBLIC_BASE_URL="https://yourramble.com",
        TRACKING_BASE_URL="https://yourramble.com",
    )
    def test_crm_filters_by_opened_tracking_links(self):
        self.client.force_login(self.superuser)
        self.contact.outreach_email_status = "approved"
        self.contact.outreach_email_body = "Hi Ada"
        self.contact.outreach_email_opened_at = timezone.now()
        self.contact.save(
            update_fields=[
                "outreach_email_status",
                "outreach_email_body",
                "outreach_email_opened_at",
            ]
        )
        CrmContact.objects.create(
            first_name="Sam",
            business_name="Unopened Link Co",
            tracking_slug="unopened-link-co",
            outreach_email_status="approved",
            outreach_email_body="Hi Sam",
        )
        opened = self.client.get(reverse("crm"), {"opened": "opened"})
        self.assertEqual(opened.status_code, 200)
        self.assertEqual(opened.context["crm_opened_filter"], "opened")
        self.assertContains(opened, "Analytical Engines")
        self.assertNotContains(opened, "Unopened Link Co")
        self.assertContains(opened, 'name="opened"')
        self.assertContains(opened, "Any opened")
        self.assertContains(
            opened, "https://yourramble.com/signup/?ref=analytical-engines"
        )
        self.assertContains(opened, 'value="opened" selected')

        not_opened = self.client.get(reverse("crm"), {"opened": "not_opened"})
        self.assertEqual(not_opened.status_code, 200)
        self.assertEqual(not_opened.context["crm_opened_filter"], "not_opened")
        self.assertContains(not_opened, "Unopened Link Co")
        self.assertNotContains(not_opened, "Analytical Engines")

    def test_crm_filters_by_bounced_outreach_email(self):
        self.client.force_login(self.superuser)
        self.contact.email = "ada@example.com"
        self.contact.outreach_email_bounced = True
        self.contact.save(update_fields=["email", "outreach_email_bounced"])
        CrmContact.objects.create(
            first_name="Sam",
            business_name="Deliverable Co",
            email="sam@example.com",
            tracking_slug="deliverable-co",
        )
        bounced = self.client.get(reverse("crm"), {"bounced": "bounced"})
        self.assertEqual(bounced.status_code, 200)
        self.assertEqual(bounced.context["crm_bounced_filter"], "bounced")
        self.assertContains(bounced, "Analytical Engines")
        self.assertNotContains(bounced, "Deliverable Co")
        self.assertContains(bounced, 'is-bounced')
        self.assertContains(bounced, "Any bounced")

        not_bounced = self.client.get(reverse("crm"), {"bounced": "not_bounced"})
        self.assertEqual(not_bounced.status_code, 200)
        self.assertContains(not_bounced, "Deliverable Co")
        self.assertNotContains(not_bounced, 'is-bounced"')

    def test_crm_filters_by_response(self):
        self.client.force_login(self.superuser)
        self.contact.response = CrmContact.Response.DECLINED
        self.contact.response_reason = "Not interested"
        self.contact.save(update_fields=["response", "response_reason"])
        CrmContact.objects.create(
            first_name="Sam",
            business_name="No Response Co",
            tracking_slug="no-response-co",
        )
        declined = self.client.get(reverse("crm"), {"response": "declined"})
        self.assertEqual(declined.status_code, 200)
        self.assertEqual(declined.context["crm_response_filter"], "declined")
        self.assertContains(declined, "Declined")
        self.assertNotContains(declined, "No Response Co")
        self.assertContains(declined, 'name="response"')
        self.assertContains(declined, "Any response")

        none = self.client.get(reverse("crm"), {"response": "none"})
        self.assertEqual(none.context["crm_response_filter"], "none")
        self.assertContains(none, "No Response Co")
        self.assertNotContains(none, "Analytical Engines")

    def test_crm_filters_by_stage_and_last_contacted(self):
        self.client.force_login(self.superuser)
        self.contact.stage = "emailed"
        self.contact.last_contacted_on = timezone.localdate()
        self.contact.save(update_fields=["stage", "last_contacted_on"])
        CrmContact.objects.create(
            first_name="Sam",
            business_name="Cold Lead Co",
            tracking_slug="cold-lead-co",
            stage="not_contacted",
        )
        by_stage = self.client.get(reverse("crm"), {"stage": "emailed"})
        self.assertEqual(by_stage.status_code, 200)
        self.assertContains(by_stage, "Analytical Engines")
        self.assertNotContains(by_stage, "Cold Lead Co")
        self.assertEqual(by_stage.context["crm_stage_filter"], "emailed")
        self.assertContains(by_stage, 'name="stage"')
        self.assertContains(by_stage, "All stages")

        never = self.client.get(reverse("crm"), {"last_contacted": "never"})
        self.assertEqual(never.status_code, 200)
        self.assertContains(never, "Cold Lead Co")
        self.assertNotContains(never, "Analytical Engines")
        self.assertEqual(never.context["crm_last_contacted_filter"], "never")
        self.assertContains(never, 'name="last_contacted"')
        self.assertContains(never, "Any last contact")

        recent = self.client.get(reverse("crm"), {"last_contacted": "7d"})
        self.assertEqual(recent.status_code, 200)
        self.assertContains(recent, "Analytical Engines")
        self.assertNotContains(recent, "Cold Lead Co")

    def test_crm_sorts_by_last_contacted(self):
        self.client.force_login(self.superuser)
        self.contact.last_contacted_on = timezone.localdate() - timedelta(days=10)
        self.contact.save(update_fields=["last_contacted_on"])
        newer = CrmContact.objects.create(
            first_name="Zoe",
            business_name="Zebra Outreach",
            tracking_slug="zebra-outreach",
            last_contacted_on=timezone.localdate(),
        )
        CrmContact.objects.create(
            first_name="No",
            business_name="Never Touch",
            tracking_slug="never-touch",
        )

        newest_first = self.client.get(reverse("crm"), {"sort": "last_contacted_desc"})
        self.assertEqual(newest_first.status_code, 200)
        self.assertEqual(newest_first.context["crm_sort"], "last_contacted_desc")
        self.assertContains(newest_first, 'name="sort"')
        ordered = list(newest_first.context["contacts"])
        self.assertEqual(ordered[0].pk, newer.pk)
        self.assertEqual(ordered[1].pk, self.contact.pk)
        self.assertIsNone(ordered[2].last_contacted_on)

        oldest_first = self.client.get(reverse("crm"), {"sort": "last_contacted_asc"})
        ordered_asc = list(oldest_first.context["contacts"])
        self.assertEqual(ordered_asc[0].pk, self.contact.pk)
        self.assertEqual(ordered_asc[1].pk, newer.pk)

    @override_settings(
        PUBLIC_BASE_URL="https://yourramble.com",
        TRACKING_BASE_URL="https://yourramble.com",
    )
    def test_crm_outreach_email_draft_and_approve(self):
        self.client.force_login(self.superuser)

        save = self.client.post(
            reverse("crm_email_save", args=[self.contact.pk]),
            {
                "outreach_email_subject": "Quick note",
                "outreach_email_body": "Hi Ada,\n\nThought of you.",
                "page": "1",
            },
        )
        self.assertEqual(save.status_code, 302)
        self.contact.refresh_from_db()
        self.assertEqual(self.contact.outreach_email_status, "draft")
        self.assertEqual(self.contact.outreach_email_subject, "Quick note")
        self.assertIn("Thought of you", self.contact.outreach_email_body)
        self.assertIn(
            "https://yourramble.com/signup/?ref=analytical-engines",
            self.contact.outreach_email_body,
        )

        drafted = self.client.get(reverse("crm"))
        self.assertContains(drafted, ">Opened</th>")
        self.assertContains(drafted, "crm-open-badge")
        self.assertContains(drafted, ">No</span>")
        self.assertNotContains(drafted, "Outreach email")

        approve = self.client.post(
            reverse("crm_email_approve", args=[self.contact.pk]),
            {
                "outreach_email_subject": "Quick note",
                "outreach_email_body": self.contact.outreach_email_body,
                "page": "1",
            },
        )
        self.assertEqual(approve.status_code, 302)
        self.contact.refresh_from_db()
        self.assertEqual(self.contact.outreach_email_status, "approved")
        approved = self.client.get(reverse("crm"))
        self.assertContains(approved, "crm-open-badge")

    def test_crm_tracking_open_requires_three_seconds(self):
        from django.utils import timezone
        from datetime import timedelta

        # Confirm before start should begin the timer, not mark opened.
        too_soon = self.client.post(
            reverse("crm_tracking_open_confirm", args=[self.contact.tracking_slug])
        )
        self.assertEqual(too_soon.status_code, 409)
        self.assertEqual(too_soon.json()["status"], "too_soon")
        self.contact.refresh_from_db()
        self.assertIsNotNone(self.contact.outreach_email_open_started_at)
        self.assertIsNone(self.contact.outreach_email_opened_at)

        start = self.client.post(
            reverse("crm_tracking_open_start", args=[self.contact.tracking_slug])
        )
        self.assertEqual(start.status_code, 200)
        self.assertEqual(start.json()["status"], "started")

        early = self.client.post(
            reverse("crm_tracking_open_confirm", args=[self.contact.tracking_slug])
        )
        self.assertEqual(early.status_code, 409)
        self.assertIn("retry_after_ms", early.json())
        self.contact.refresh_from_db()
        self.assertIsNone(self.contact.outreach_email_opened_at)

        self.contact.outreach_email_open_started_at = timezone.now() - timedelta(seconds=3)
        self.contact.save(update_fields=["outreach_email_open_started_at"])
        confirm = self.client.post(
            reverse("crm_tracking_open_confirm", args=[self.contact.tracking_slug])
        )
        self.assertEqual(confirm.status_code, 200)
        self.assertEqual(confirm.json()["status"], "opened")
        self.contact.refresh_from_db()
        self.assertIsNotNone(self.contact.outreach_email_opened_at)

        self.client.force_login(self.superuser)
        self.contact.outreach_email_status = "draft"
        self.contact.outreach_email_body = "Hello"
        self.contact.save(
            update_fields=["outreach_email_status", "outreach_email_body", "updated_at"]
        )
        listed = self.client.get(reverse("crm"))
        self.assertContains(listed, 'crm-open-badge is-opened')
        self.assertContains(listed, ">Yes</span>")

    def test_crm_tracking_open_ignores_prefetch(self):
        ignored = self.client.post(
            reverse("crm_tracking_open_start", args=[self.contact.tracking_slug]),
            HTTP_SEC_PURPOSE="prefetch",
        )
        self.assertEqual(ignored.status_code, 204)
        self.contact.refresh_from_db()
        self.assertIsNone(self.contact.outreach_email_open_started_at)

    def test_signed_in_home_keeps_ref_for_open_tracking(self):
        self.client.force_login(self.superuser)
        response = self.client.get("/?ref=analytical-engines")
        self.assertEqual(response.status_code, 302)
        self.assertIn("ref=analytical-engines", response["Location"])
        landed = self.client.get(response["Location"])
        self.assertEqual(landed.status_code, 200)
        self.assertContains(landed, "crm-open-track.js")

    def test_signed_in_signup_keeps_ref_for_open_tracking(self):
        self.client.force_login(self.superuser)
        response = self.client.get("/signup/?ref=analytical-engines")
        self.assertEqual(response.status_code, 302)
        self.assertIn("ref=analytical-engines", response["Location"])
        landed = self.client.get(response["Location"])
        self.assertEqual(landed.status_code, 200)
        self.assertContains(landed, "crm-open-track.js")


def _apple_transaction(**overrides):
    values = {
        "original_transaction_id": "1000001",
        "product_id": "com.rambleapp.app.monthly",
        "bundle_id": "com.rambleapp.app",
        "expires_at": timezone.now() + timedelta(days=7),
        "revocation_date": None,
        "offer_type": 1,
        "environment": "Sandbox",
    }
    values.update(overrides)
    return AppleTransaction(**values)


@override_settings(
    APPLE_ISSUER_ID="",
    APPLE_KEY_ID="",
    APPLE_PRIVATE_KEY="",
    APPLE_PRIVATE_KEY_PATH="",
)
class AppleBillingAPITests(TestCase):
    def setUp(self):
        self.welcome_patch = patch("accounts.apple_billing.send_welcome_email")
        self.check_in_patch = patch("accounts.apple_billing.schedule_check_in_email_for_user")
        self.welcome_patch.start()
        self.check_in_patch.start()
        self.addCleanup(self.welcome_patch.stop)
        self.addCleanup(self.check_in_patch.stop)
        self.user = User.objects.create_user(
            "apple@example.com",
            "password12",
            account_active=False,
        )
        login = self.client.post(
            "/api/auth/login/",
            {"email": self.user.email, "password": "password12"},
            content_type="application/json",
        )
        self.token = login.json()["token"]

    def test_register_rejects_duplicate_email(self):
        response = self.client.post(
            "/api/auth/signup-check/",
            {"email": "Apple@example.com", "password": "password12"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("already exists", response.json()["detail"])

    @patch("accounts.apple_billing.verify_signed_transaction")
    def test_register_creates_account_only_after_apple_payment(self, mock_verify):
        mock_verify.return_value = _apple_transaction()
        response = self.client.post(
            "/api/auth/register/",
            {
                "email": "paid@example.com",
                "password": "password12",
                "signed_transaction": "signed-jws",
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.json()["account_active"])
        user = User.objects.get(email="paid@example.com")
        self.assertTrue(user.account_active)
        self.assertEqual(user.apple_original_transaction_id, "1000001")

    @patch("accounts.apple_billing.verify_signed_transaction")
    def test_verify_activates_account(self, mock_verify):
        mock_verify.return_value = _apple_transaction()
        response = self.client.post(
            "/api/apple/verify/",
            {"signed_transaction": "signed-jws"},
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Token {self.token}",
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["account_active"])
        self.user.refresh_from_db()
        self.assertTrue(self.user.account_active)
        self.assertEqual(self.user.apple_original_transaction_id, "1000001")
        self.assertEqual(self.user.apple_subscription_status, "trialing")

    @patch("accounts.apple_billing.verify_signed_transaction")
    def test_verify_rejects_transaction_owned_by_another_account(self, mock_verify):
        mock_verify.return_value = _apple_transaction()
        User.objects.create_user(
            "other@example.com",
            "password12",
            apple_original_transaction_id="1000001",
            apple_subscription_status="active",
            apple_expires_at=timezone.now() + timedelta(days=20),
        )
        response = self.client.post(
            "/api/apple/verify/",
            {"signed_transaction": "signed-jws"},
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Token {self.token}",
        )
        self.assertEqual(response.status_code, 400)
        self.user.refresh_from_db()
        self.assertFalse(self.user.account_active)

    def test_stripe_cancel_keeps_apple_subscriber_active(self):
        apply_apple_transaction(self.user, _apple_transaction(offer_type=None))
        self.user.stripe_customer_id = "cus_mixed"
        self.user.stripe_subscription_id = "sub_mixed"
        self.user.subscription_status = "active"
        self.user.save(
            update_fields=["stripe_customer_id", "stripe_subscription_id", "subscription_status"]
        )
        handle_webhook_event(
            {
                "id": "evt_mixed_cancel",
                "type": "customer.subscription.deleted",
                "data": {
                    "object": {
                        "id": "sub_mixed",
                        "customer": "cus_mixed",
                        "status": "canceled",
                    }
                },
            }
        )
        self.user.refresh_from_db()
        self.assertTrue(self.user.account_active)
        self.assertEqual(self.user.subscription_status, "canceled")

    def test_apple_expiry_keeps_stripe_subscriber_active(self):
        self.user.account_active = True
        self.user.stripe_subscription_id = "sub_keep"
        self.user.subscription_status = "active"
        self.user.save(
            update_fields=["account_active", "stripe_subscription_id", "subscription_status"]
        )
        apply_apple_transaction(
            self.user,
            _apple_transaction(
                expires_at=timezone.now() - timedelta(days=1),
                offer_type=None,
            ),
            notification_type="EXPIRED",
        )
        self.user.refresh_from_db()
        self.assertTrue(self.user.account_active)
        self.assertEqual(self.user.apple_subscription_status, "expired")

    @patch("accounts.apple_billing.verify_signed_notification")
    @patch("accounts.apple_billing.verify_signed_transaction")
    def test_apple_notification_is_idempotent(self, mock_tx, mock_notification):
        apply_apple_transaction(self.user, _apple_transaction(offer_type=None))
        mock_tx.return_value = _apple_transaction(
            expires_at=timezone.now() - timedelta(hours=1),
            offer_type=None,
        )
        mock_notification.return_value = type(
            "Payload",
            (),
            {
                "notificationUUID": "note-1",
                "notificationType": type("T", (), {"value": "EXPIRED"})(),
                "rawNotificationType": "EXPIRED",
                "data": type("D", (), {"signedTransactionInfo": "signed-tx"})(),
            },
        )()
        first = self.client.post(
            "/api/apple/notifications/",
            {"signedPayload": "signed-payload"},
            content_type="application/json",
        )
        second = self.client.post(
            "/api/apple/notifications/",
            {"signedPayload": "signed-payload"},
            content_type="application/json",
        )
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(ProcessedAppleNotification.objects.count(), 1)
        self.user.refresh_from_db()
        self.assertFalse(self.user.account_active)

    @patch("accounts.apple_billing.verify_signed_transaction")
    def test_retry_after_lost_registration_response(self, verify):
        verify.return_value = _apple_transaction()
        body = dict(email="recover@example.com", password="password12", signed_transaction="jws")

        def register():
            return self.client.post("/api/auth/register/", body, content_type="application/json")

        first = register()
        self.assertEqual(first.status_code, 201)
        self.assertEqual(register().json()["token"], first.json()["token"])
        self.assertEqual(User.objects.filter(email=body["email"]).count(), 1)
        verify.return_value = _apple_transaction(original_transaction_id="different")
        self.assertNotIn("token", register().json())
        verify.return_value = _apple_transaction()
        body["password"] = "incorrect-password"
        self.assertNotIn("token", register().json())

    def test_subscription_owner_unique_but_blank_allowed(self):
        apply_apple_transaction(self.user, _apple_transaction())
        other = User.objects.create_user("other@example.com")
        User.objects.create_user("another@example.com")
        with self.assertRaises(IntegrityError), transaction.atomic():
            User.objects.filter(pk=other.pk).update(apple_original_transaction_id="1000001")

    def test_missed_expiry_disables_access_on_profile_and_sweep(self):
        apply_apple_transaction(self.user, _apple_transaction())
        self.user.apple_expires_at = timezone.now() - timedelta(seconds=1)
        self.user.save()
        response = self.client.get("/api/auth/me/", HTTP_AUTHORIZATION=f"Token {self.token}")
        self.assertFalse(response.json()["account_active"])
        denied = self.client.post(reverse("api-transcription-stream-token"),
                                  HTTP_AUTHORIZATION=f"Token {self.token}")
        self.assertEqual(denied.status_code, 403)
        self.user.refresh_from_db()
        self.assertFalse(self.user.account_active)
        User.objects.filter(pk=self.user.pk).update(account_active=True)
        self.assertEqual(expire_apple_access(), 1)
        User.objects.filter(pk=self.user.pk).update(account_active=True, subscription_status="active")
        self.assertEqual(expire_apple_access(), 0)

    def test_billing_retry_only_allows_confirmed_unexpired_grace(self):
        apply_apple_transaction(self.user, _apple_transaction(store_status="billing_retry"))
        self.assertFalse(self.user.account_active)
        apply_apple_transaction(self.user, _apple_transaction(store_status="grace"))
        self.assertFalse(self.user.account_active)
        apply_apple_transaction(self.user, _apple_transaction(
            store_status="grace", grace_expires_at=timezone.now() + timedelta(hours=1)))
        self.assertTrue(self.user.account_active)
        self.assertEqual(expire_apple_access(), 0)
        self.user.apple_grace_expires_at = timezone.now() - timedelta(seconds=1)
        self.user.save()
        self.assertEqual(expire_apple_access(), 1)

    @patch("accounts.apple_billing.verify_signed_notification")
    @patch("accounts.apple_billing.verify_signed_transaction")
    def test_cancel_resume_expiry_and_restart(self, verify, notification):
        verify.return_value = _apple_transaction()
        apply_apple_transaction(self.user, verify.return_value)

        def send(kind, subtype=""):
            notification.return_value = SimpleNamespace(
                notificationType=kind, subtype=subtype, data=SimpleNamespace(signedTransactionInfo="tx"))
            result = self.client.post("/api/apple/notifications/", {"signedPayload": "payload"},
                                      content_type="application/json")
            self.assertEqual(result.status_code, 200)
            self.user.refresh_from_db()

        send("DID_CHANGE_RENEWAL_STATUS", "AUTO_RENEW_DISABLED")
        self.assertFalse(self.user.apple_auto_renew)
        self.assertTrue(self.user.account_active)
        send("DID_CHANGE_RENEWAL_STATUS", "AUTO_RENEW_ENABLED")
        self.assertTrue(self.user.apple_auto_renew)
        send("EXPIRED")
        self.assertFalse(self.user.account_active)
        verify.return_value = _apple_transaction(expires_at=timezone.now() + timedelta(days=30))
        send("SUBSCRIBED")
        self.assertTrue(self.user.account_active)

    def test_settings_shows_apple_billing_copy(self):
        apply_apple_transaction(self.user, _apple_transaction(offer_type=None))
        self.client.force_login(self.user)
        response = self.client.get(reverse("settings"))
        self.assertContains(response, "billed through Apple")
        self.assertNotContains(response, "No Stripe customer on this account yet.")
