# Copyright 2026 Akretion France (https://www.akretion.com/)
# @author: Alexis de Lattre <alexis.delattre@akretion.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from unittest import mock

from oauthlib.oauth2 import TokenExpiredError

from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase


@tagged("post_install", "-at_install")
class TestCronSessionRenewal(TransactionCase):
    """The directory sync cron must not keep one session for its whole run.

    The access token of the platform (client_credentials) lasts about
    30 minutes, and a run on 1,652 partners takes 17 to 28 minutes. The platform
    is simulated: no network access.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, tracking_disable=True))
        cls.partner_obj = cls.env["res.partner"]
        cls.company = cls.env.company
        cls.company.fr_ctc_auth_method = "client_credentials"

    def _create_partners(self, count):
        partners = self.partner_obj.create(
            [{"name": f"Cron session partner {i}"} for i in range(count)]
        )
        return partners, [("id", "in", partners.ids)]

    def _run(self, domain, sync_side_effect, renew_side_effect=None):
        """Run the loop with a simulated platform.

        Returns (session returned, list of the sessions used by the syncs,
        number of sessions asked, result)."""
        sessions_used = []
        sessions_asked = []
        self.token_writes = []

        def fake_get_session(company_self):
            if renew_side_effect:
                renew_side_effect(len(sessions_asked))
            session = f"session-{len(sessions_asked) + 1}"
            sessions_asked.append(session)
            return session

        def fake_sync(partner_self, session, result, peppol_status_update=True):
            sessions_used.append((partner_self.id, session))
            if sync_side_effect:
                sync_side_effect(partner_self, session, len(sessions_used))

        def fake_write_token(company_self, token):
            self.token_writes.append(token)

        result = {"logs": []}
        with (
            mock.patch.object(
                self.env.registry["res.company"],
                "_fr_ctc_get_session",
                fake_get_session,
            ),
            mock.patch.object(
                self.env.registry["res.company"],
                "_fr_ctc_write_token",
                fake_write_token,
            ),
            mock.patch.object(
                self.env.registry["res.partner"], "_fr_directory_sync", fake_sync
            ),
        ):
            session = self.partner_obj._fr_directory_cron_sync_partners(
                domain, "test", "session-0", result
            )
        return session, sessions_used, sessions_asked, result

    def _warnings(self, result):
        return [msg for (level, msg) in result["logs"] if level == "warning"]

    def test_session_asked_again_every_100_partners(self):
        partners, domain = self._create_partners(250)
        session, used, asked, result = self._run(domain, None)
        # renewed before the 101st and the 201st partner, not at the start
        self.assertEqual(asked, ["session-1", "session-2"])
        self.assertEqual(len(used), 250)
        sessions = [s for (_pid, s) in used]
        self.assertEqual(set(sessions[:100]), {"session-0"})
        self.assertEqual(set(sessions[100:200]), {"session-1"})
        self.assertEqual(set(sessions[200:]), {"session-2"})
        # the caller gets the last session, to give it to the next batch
        self.assertEqual(session, "session-2")
        self.assertFalse(self._warnings(result))
        # a periodic renewal reuses the stored token while it is valid
        self.assertFalse(self.token_writes)

    def test_less_than_100_partners_do_not_ask_again(self):
        partners, domain = self._create_partners(100)
        session, used, asked, result = self._run(domain, None)
        self.assertFalse(asked)
        self.assertEqual(session, "session-0")
        self.assertEqual(len(used), 100)

    def test_auth_error_asks_a_new_session_and_retries_once(self):
        partners, domain = self._create_partners(5)

        def sync_side_effect(partner, session, call_nr):
            # the third call is refused by the platform: HTTP 401
            if call_nr == 3:
                err = RuntimeError(
                    "GET request on https://api.example.org/siren failed (401). "
                    "Error code: None. Error message: None."
                )
                raise UserError("Failed to query directory. Error: %s" % err) from err

        session, used, asked, result = self._run(domain, sync_side_effect)
        self.assertEqual(asked, ["session-1"])
        # 5 partners + 1 retry
        self.assertEqual(len(used), 6)
        self.assertEqual(used[2][0], used[3][0])  # same partner, tried twice
        self.assertEqual(used[2][1], "session-0")
        self.assertEqual(used[3][1], "session-1")
        # the next partners use the new session
        self.assertEqual({s for (_pid, s) in used[3:]}, {"session-1"})
        self.assertFalse(self._warnings(result))
        # the stored token is refused by the platform: it must be marked as
        # expired, otherwise the new session would reuse it
        self.assertEqual(len(self.token_writes), 1)
        self.assertFalse(self.token_writes[0]["access_token"])
        self.assertFalse(self.token_writes[0]["expires_at"])

    def test_auth_error_with_authorization_code_keeps_the_refresh_token(self):
        self.company.fr_ctc_auth_method = "authorization_code"
        partners, domain = self._create_partners(2)

        def sync_side_effect(partner, session, call_nr):
            if call_nr == 1:
                raise UserError("failed (401)")

        session, used, asked, result = self._run(domain, sync_side_effect)
        self.assertEqual(asked, ["session-1"])
        self.assertFalse(self.token_writes)

    def test_failed_attempt_leaves_no_partial_write(self):
        partners, domain = self._create_partners(1)
        partner = partners

        def sync_side_effect(partner_rec, session, call_nr):
            partner_rec.write({"comment": "written by attempt %s" % call_nr})
            if call_nr == 1:
                raise UserError("failed (401)")

        session, used, asked, result = self._run(domain, sync_side_effect)
        # the first attempt was rolled back, the second one is kept
        self.assertIn("attempt 2", partner.comment)

    def test_expired_token_asks_a_new_session_and_retries_once(self):
        partners, domain = self._create_partners(3)

        def sync_side_effect(partner, session, call_nr):
            if call_nr == 2:
                # oauthlib refuses to use an expired token
                try:
                    raise TokenExpiredError()
                except TokenExpiredError as e:
                    raise ConnectionError("GET request failed.") from e

        session, used, asked, result = self._run(domain, sync_side_effect)
        self.assertEqual(asked, ["session-1"])
        self.assertEqual(len(used), 4)
        self.assertFalse(self._warnings(result))

    def test_other_error_is_only_logged(self):
        partners, domain = self._create_partners(3)

        def sync_side_effect(partner, session, call_nr):
            if call_nr == 2:
                raise UserError("SIREN is not valid")

        session, used, asked, result = self._run(domain, sync_side_effect)
        self.assertFalse(asked)
        self.assertEqual(len(used), 3)
        warnings = self._warnings(result)
        self.assertEqual(len(warnings), 1)
        self.assertIn("SIREN is not valid", warnings[0])

    def test_auth_error_again_after_retry_is_logged(self):
        partners, domain = self._create_partners(2)

        def sync_side_effect(partner, session, call_nr):
            if call_nr in (1, 2):
                raise UserError("failed (401)")

        session, used, asked, result = self._run(domain, sync_side_effect)
        # only one new session for the partner that failed twice
        self.assertEqual(asked, ["session-1"])
        self.assertEqual(len(used), 3)
        self.assertEqual(len(self._warnings(result)), 1)

    def test_failure_to_renew_keeps_the_previous_session(self):
        partners, domain = self._create_partners(101)

        def renew_side_effect(nr):
            raise UserError("platform is down")

        session, used, asked, result = self._run(domain, None, renew_side_effect)
        self.assertEqual(session, "session-0")
        self.assertEqual({s for (_pid, s) in used}, {"session-0"})
        self.assertEqual(len(used), 101)
        warnings = self._warnings(result)
        self.assertEqual(len(warnings), 1)
        self.assertIn("platform is down", warnings[0])
