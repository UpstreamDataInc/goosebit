# Set up Google SSO

Before you begin, make sure users can reach gooseBit over HTTPS at a URL such as
`https://goosebit.example.com` and that you can configure a Google Cloud project. Apply the database migrations
for your deployment before enabling SSO. The gooseBit Docker image applies migrations on startup. If you run
gooseBit from a Poetry checkout, run `poetry run aerich upgrade` against the deployment's database.

## Create a Google OAuth client

1. In Google Cloud Console, select your project and open **Google Auth Platform → Branding**. Complete the
   consent screen setup if the project is new.
2. Under **Audience**, select **Internal** if your project belongs to your Google Workspace organization and
   the app is for that organization. Otherwise, select **External**. If you use External in testing, configure
   the accounts that should be able to test sign-in.
3. Under **Clients**, select **Create client**, choose **Web application**, and give it a name such as `gooseBit`.
4. Under **Authorized redirect URIs**, add `https://goosebit.example.com/sso/callback`, replacing the example host
   with your deployment's host. Use the same scheme, host, port, and path in Google Cloud and `goosebit.yaml`.
5. Create the client and save its client ID and secret for the next step.

[Google's OAuth client setup guide](https://developers.google.com/workspace/guides/create-credentials#oauth-client-id) ·
[Google's consent setup guide](https://developers.google.com/workspace/marketplace/configure-oauth-consent-screen)

## Configure gooseBit

Add the following to the `goosebit.yaml` used by your deployment. Use the client ID and redirect URI from Google Cloud.

```yaml
standard_login_enabled: true

sso:
  issuer: https://accounts.google.com
  client_id: your-client-id.apps.googleusercontent.com
  client_secret: "your-client-secret"
  client_auth_method: client_secret_post
  redirect_uri: https://goosebit.example.com/sso/callback
  google:
    workspace_domain: example.com
```

Store the secret in a private configuration file or provide it to the gooseBit process as
`GOOSEBIT_SSO__CLIENT_SECRET`. The environment variable takes precedence over the YAML value, and you can omit
the YAML key when using it.

Set `sso.google.workspace_domain` to the exact Workspace domain you want to allow. You can override the YAML value
with `GOOSEBIT_SSO__GOOGLE__WORKSPACE_DOMAIN`. gooseBit checks the `hd` claim in Google's signed ID token and
rejects tokens with a missing or different domain. Omit the setting to allow Google accounts that are eligible
under your OAuth app's audience settings. [Google's ID token documentation](https://developers.google.com/identity/openid-connect/openid-connect#obtainuserinfo)

Restart gooseBit to load the configuration.

To set `sso.account_links` through the environment, use a JSON object in
`GOOSEBIT_SSO__ACCOUNT_LINKS`, such as `{"TeamUser":"member@example.com"}`. JSON and YAML preserve the exact subject case.
The JSON object overrides individual entries. Other YAML entries stay in place, including when the JSON object
is `{}`. To replace the subject mapped to a username, remove the old YAML entry before adding the new one.

## Verify sign-in and assign permissions

1. If this is a new deployment, open `/setup` and create the first administrator with a password.
2. In a separate browser session, open `/login`, choose **Sign in with SSO**, and select a permitted Google
   account. A newly created SSO account starts with the permissions in `sso.default_permissions`, which is empty
   by default. The **Access pending** page shows the username to share with your administrator.
3. In your administrator session, open **Settings → Users** and grant the Google user's gooseBit account the
   permissions it needs. Select **Retry** on the **Access pending** page and verify access to the expected pages.
4. If you configured a Workspace domain, also check that an account outside that domain cannot sign in.

Set `sso.link_accounts_by_email: true` to link an existing gooseBit account on first sign-in when its username
exactly matches a verified Gmail or Google Workspace address. The account keeps its existing permissions
and status. For other addresses, use `sso.account_links` to map the user's Google subject to their gooseBit
username. [Google's email ownership rules](https://developers.google.com/identity/gsi/web/guides/verify-google-id-token)

## Require SSO for users

Once an administrator has verified they can sign in through Google and manage users, you can set
`standard_login_enabled: false` and restart gooseBit. The login page redirects to Google automatically,
including after logout. If your Google session is still active, Google may sign you back in immediately.
After a failed sign-in, the login page offers a **Sign in with SSO** button. Password sign-in, existing password
sessions, and manual user creation are disabled. API keys remain available.

For a fresh deployment that must start in SSO-only mode, set `sso.bootstrap_admin_subject` to the intended
administrator's Google subject, then select **Set up admin with SSO** at `/setup`. Remove the setting after
the initial administrator is created.

## Replace the OAuth client

When the issuer and OIDC subjects stay the same, migrate existing account links before switching the client ID.
Use the exact `sub` strings from the identity provider or verified ID tokens for the linked users, including
an administrator in an SSO-only deployment. GooseBit stores hashes of those subjects and cannot export the
original values. Save the subjects as a JSON array of strings in `subjects.json`.

Stop gooseBit and back up its database. With the deployment's database and **current** SSO client still set in
the configuration, run the following in the same environment gooseBit normally runs in.

```sh
python -m goosebit.auth.migrate_sso_client NEW_CLIENT_ID subjects.json
```

The command checks every stored SSO link because the hashes do not identify which client created them. If the
file omits linked accounts, the command lists their usernames and rolls back. Pass `--allow-partial` only when
you intend to leave those links unchanged. The listed users may lose access after the switch. An unknown subject
or a conflicting link on the replacement client always causes a rollback.

After the command succeeds, set the new client ID and secret, restart gooseBit, and verify that the administrator
can sign in. Users need to sign in again with the replacement client.

## Troubleshoot sign-in

| Symptom                                           | What to check                                                                                                                                                                                 |
| ------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Sign in with SSO** is missing                   | Confirm gooseBit loaded the `sso` section and restarted. On a fresh deployment, complete `/setup` first.                                                                                      |
| Google shows `redirect_uri_mismatch`              | Compare `sso.redirect_uri` with the OAuth client's authorized redirect URI, including the HTTPS scheme and `/sso/callback` path.                                                              |
| Google blocks access before returning to gooseBit | Check the OAuth app's audience and testing access in Google Cloud.                                                                                                                            |
| Google returns to gooseBit but sign-in fails      | Check the gooseBit logs for the reason. Verify the client ID and secret, try from the HTTPS deployment URL, and confirm the account's Workspace domain matches `sso.google.workspace_domain`. |
| Sign-in works but pages are unavailable           | Confirm the account's permissions in **Settings → Users**.                                                                                                                                    |
