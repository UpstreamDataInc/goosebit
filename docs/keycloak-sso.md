# Set up Keycloak SSO

This guide connects gooseBit to a Keycloak realm and maps Keycloak realm roles to gooseBit permissions, so you
manage access in Keycloak. Before you begin, make sure users can reach gooseBit over HTTPS at a URL such as
`https://goosebit.example.com`. Apply the database migrations for your deployment before enabling SSO. The gooseBit
Docker image applies migrations on startup. If you run gooseBit from a Poetry checkout, run
`poetry run aerich upgrade` against the deployment's database.

## Create a Keycloak client

1. In the Keycloak admin console, select your realm and open **Clients → Create client**. Keep **OpenID Connect**
   as the client type, set **Client ID** to `goosebit`, and select **Next**.
2. Turn on **Client authentication**. Under **Authentication flow**, keep **Standard flow** and clear
   **Direct access grants**. Select **Next**.
3. Set **Valid redirect URIs** to `https://goosebit.example.com/sso/callback`, replacing the example host with your
   deployment's host, and select **Save**.
4. On the client's **Credentials** tab, copy the client secret.

gooseBit always sends a PKCE `S256` challenge, so you can also require PKCE in the client's advanced settings.

## Create and assign roles

1. Open **Realm roles → Create role** and create a role for each level of access, such as `goosebit-admin`,
   `goosebit-operator`, and `goosebit-viewer`.
2. Assign the roles to users on their **Role mapping** tab, or assign them to groups.

Every user holds the realm's default roles, such as `default-roles-<realm>`. Map those only to permissions that
every user in the realm should have.

## Add the roles to the ID token

gooseBit reads roles from the signed ID token. Keycloak's built-in realm roles mapper only adds them to the
access token, so add a mapper for the gooseBit client.

1. Open **Clients → goosebit → Client scopes** and select **goosebit-dedicated**.
2. Select **Configure a new mapper** or **Add mapper → By configuration**, and choose **User Realm Role**.
3. Set **Name** to `realm roles` and **Token Claim Name** to `realm_access.roles`. Turn on **Multivalued** and
   **Add to ID token**, then select **Save**.

To use client roles instead, choose **User Client Role**, select the `goosebit` client, set **Token Claim Name**
to `resource_access.goosebit.roles`, and use that path as `sso.roles_claim` below.

## Configure gooseBit

Add the following to the `goosebit.yaml` used by your deployment. The issuer is your Keycloak URL followed by
`/realms/` and the realm name.

```yaml
standard_login_enabled: true

sso:
  issuer: https://keycloak.example.com/realms/example
  client_id: goosebit
  client_secret: "your-client-secret"
  redirect_uri: https://goosebit.example.com/sso/callback
  roles_claim: realm_access.roles
  role_permissions:
    goosebit-admin: ["*"]
    goosebit-operator:
      - goosebit.device.read
      - goosebit.device.write
      - goosebit.software
      - goosebit.rollout
    goosebit-viewer:
      - goosebit.device.read
      - goosebit.software.read
      - goosebit.rollout.read
```

A permission includes the permissions below it, so `goosebit.software` grants reading, writing, and deleting
software. gooseBit refuses to start if the mapping contains an unknown permission. Roles without an entry grant
nothing.

Store the secret in a private configuration file or provide it as `GOOSEBIT_SSO__CLIENT_SECRET`. To set the
mapping through the environment, use a JSON object in `GOOSEBIT_SSO__ROLE_PERMISSIONS`, such as
`{"goosebit-admin":["*"]}`. JSON and YAML preserve the exact role name case. Restart gooseBit to load the
configuration.

## How role mapping works

- Every SSO sign-in replaces the user's permissions with those of all their mapped roles. This includes accounts
  linked with `sso.account_links` or `sso.link_accounts_by_email`, and the first admin created with
  `sso.bootstrap_admin_subject`, so give administrators a role mapped to `*`. A linked account keeps the
  permissions from its last SSO sign-in when it signs in with a password.
- A user without a mapped role signs in without permissions and sees the **Access pending** page. After you assign
  a role in Keycloak, **Retry** signs the user in again with the new role.
- Role changes in Keycloak apply at the user's next sign-in. Until then, existing sessions keep their permissions
  for up to `session_lifetime`. To revoke access immediately, disable the user in **Settings → Users**. Disabled
  users cannot sign in, whatever their roles.
- Permission changes in **Settings → Users** only last until the user's next SSO sign-in.
- `sso.default_permissions` cannot be combined with `sso.role_permissions`.

## Verify sign-in

1. If this is a new deployment, open `/setup` and create the first administrator with a password.
2. In a separate browser session, open `/login`, choose **Sign in with SSO**, and sign in as a Keycloak user with
   the `goosebit-viewer` role. Check that the user can see devices, software, and rollouts. The account is named
   after the user's verified email address, or after their Keycloak username if the email is not verified.
3. Remove the role in Keycloak, sign out of gooseBit, and sign in again. The user now sees **Access pending**.

Signing out of gooseBit does not end the Keycloak session, so Keycloak may sign the user back in without asking for
credentials. Once an administrator can sign in through Keycloak with a role mapped to `*`, you can set
`standard_login_enabled: false` to require SSO for all users.
