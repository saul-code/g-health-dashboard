import unittest
from types import SimpleNamespace
from ingestion.authorize_gps import SCOPES, authorized_payload, client_configuration


class AuthorizationTests(unittest.TestCase):
    def setUp(self):
        self.current = {'client_id':'client', 'client_secret':'secret', 'refresh_token':'old', 'scopes':['extra.scope']}
        self.credentials = SimpleNamespace(client_id='client', client_secret='secret', refresh_token='new', token_uri='https://oauth2.googleapis.com/token')
        self.granted = SCOPES + ['extra.scope']

    def test_success_preserves_metadata_and_replaces_refresh_token(self):
        result = authorized_payload(self.current, self.credentials, ' '.join(self.granted))
        self.assertEqual(result['refresh_token'], 'new')
        self.assertEqual(result['scopes'], sorted(self.granted))
        self.assertEqual(self.current['refresh_token'], 'old')
        self.assertNotIn('token', result)

    def test_denied_scopes_reject_update(self):
        for granted in [None, [], SCOPES, self.granted[:-2]]:
            with self.subTest(granted=granted), self.assertRaises(ValueError):
                authorized_payload(self.current, self.credentials, granted)

    def test_wrong_client_or_missing_refresh_reject_update(self):
        for field, value in [('client_id', 'other'), ('client_secret', 'other'), ('refresh_token', None)]:
            with self.subTest(field=field):
                credentials = SimpleNamespace(**{**vars(self.credentials), field:value})
                with self.assertRaises(ValueError): authorized_payload(self.current, credentials, self.granted)

    def test_accepts_existing_oauth_file_formats(self):
        raw = {'client_id':'client', 'client_secret':'secret', 'auth_uri':'https://accounts.google.com/o/oauth2/auth', 'token_uri':'https://oauth2.googleapis.com/token'}
        self.assertEqual(client_configuration(raw), {'web':raw})
        self.assertEqual(client_configuration({'installed':raw}), {'installed':raw})
        with self.assertRaises(ValueError): client_configuration({'client_id':'client'})


if __name__ == '__main__': unittest.main()
