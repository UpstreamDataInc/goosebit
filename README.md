# gooseBit

<img src="https://upstreamdatainc.github.io/goosebit/img/goosebit-logo.png" style="width: 100px; height: 100px; display: block;">

[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/UpstreamDataInc/goosebit/badge)](https://scorecard.dev/viewer/?uri=github.com/UpstreamDataInc/goosebit)

---

A simplistic, opinionated remote update server implementing hawkBit™'s [DDI API](https://eclipse.dev/hawkbit/apis/ddi_api/).

## Deployment

### Docker Compose Demo

The Docker Compose demo [docker/demo/docker-compose.yml] may serve as inspiration for a containerized (cloud) deployment.
It uses PostgreSQL as the database and NGINX as a reverse proxy.

> [!WARNING]
> Do not use the demo (as-is) in production!

Make sure you have [Docker](https://www.docker.com/get-started/) (and Docker Compose) installed.
Then run:

```txt
docker compose -f docker/demo/docker-compose.yml up
```

Visit gooseBit at: [https://localhost](https://localhost)

[docker/demo/docker-compose.yml]: https://github.com/UpstreamDataInc/goosebit/blob/master/docker/demo/docker-compose.yml

### Configuration

To configure gooseBit before the first start, copy [goosebit.example.yaml] from the repository root and edit the copy:

[goosebit.example.yaml]: https://github.com/UpstreamDataInc/goosebit/blob/master/goosebit.example.yaml

```sh
cp -n goosebit.example.yaml goosebit.yaml
```

When no configuration file exists, gooseBit copies the example to `goosebit.yaml` in the working directory on first startup if that directory is writable.
GooseBit checks `GOOSEBIT_SETTINGS`, then `goosebit.yaml` in the working directory and project directory, then `/etc/goosebit.yaml`.
Environment variables override settings from the selected file.
The environment variable corresponding to e.g. the `poll_time` YAML setting would be `GOOSEBIT_POLL_TIME`.
Environment variables for nested settings are constructed using `__` as the separator:

```txt
GOOSEBIT_DEVICE_AUTH__ENABLE=true
```

Alternatively, a JSON string can be assigned:

```txt
GOOSEBIT_DEVICE_AUTH='{"enable": true}'
```

#### Single sign-on

For a walkthrough from Google Cloud setup through the first sign-in, see [Set up Google SSO](https://upstreamdatainc.github.io/goosebit/google-sso/).
To manage permissions with Keycloak roles, see [Set up Keycloak SSO](https://upstreamdatainc.github.io/goosebit/keycloak-sso/).

GooseBit supports one OpenID Connect provider per installation. For Google, create a **Web application** OAuth
client and register the exact HTTPS redirect URI used below. Apply database migrations before enabling SSO.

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

`GOOSEBIT_SSO__CLIENT_SECRET` overrides `sso.client_secret` in `goosebit.yaml`. Set
`sso.google.workspace_domain` to the hosted domain Google returns for your organization, or omit it to allow any
Google account permitted by your OAuth app. GooseBit sends the domain as a sign-in hint and requires it in the
signed `hd` claim. Existing SSO sessions must sign in again when a domain restriction is added or changed. [Google OpenID Connect documentation](https://developers.google.com/identity/openid-connect/openid-connect)

For other OpenID Connect providers, use the provider's issuer and a client that supports authorization code
flow with PKCE (`S256`). Omit the `google` block. The default client authentication method is
`client_secret_basic`. Set `client_auth_method: none` for a public client. Set `signing_algorithm` if the
provider uses a supported algorithm other than the default `RS256`, or set `scopes` to override the defaults
(`openid`, `profile`, `email`).

- **Permissions.** A new SSO user receives `sso.default_permissions` on first sign-in. The default is an
  empty list. Administrators can change permissions and disable users in **Settings → Users**. GooseBit
  uses its stored permissions for authorization.
- **Role mapping.** To manage permissions in your identity provider, map its roles to gooseBit permissions in
  `sso.role_permissions` and set `sso.roles_claim` to the ID token claim that lists the roles. The default is
  `roles`. A dotted path such as `realm_access.roles` reads a nested claim. Every SSO sign-in then replaces the
  user's permissions with those of their mapped roles, including linked accounts and the first admin. A user
  without a mapped role gets no permissions and sees the **Access pending** page. Role changes apply at the next
  sign-in, and changes in **Settings → Users** last only until then. Disabled users stay disabled. Leave
  `sso.default_permissions` empty when using role mapping. To set the mapping through the environment, use a JSON
  object in `GOOSEBIT_SSO__ROLE_PERMISSIONS`.
- **Existing accounts.** Enable `sso.link_accounts_by_email` if you trust your identity provider to verify
  email ownership. On first SSO sign-in, a verified email that exactly matches an existing gooseBit username
  links to that account and keeps its permissions and status. Explicit subject-to-username mappings in
  `sso.account_links` take precedence. Once linked, subsequent sign-ins use the provider subject.
- **First admin.** On a fresh installation with standard login enabled, create the initial admin at
  `/setup`. For a fresh SSO-only installation, set `sso.bootstrap_admin_subject` to the intended admin's
  provider subject and select **Set up admin with SSO** at `/setup`. That first user is created as
  `admin` with full permissions. The subject limits who can claim the initial admin account. Remove the
  setting once setup is complete.
- **SSO-only mode.** Set `standard_login_enabled: false` to disable password sign-in, reject existing
  password sessions, and disable manual user creation. On an existing installation, keep password sign-in enabled
  while you link an admin account or grant admin permissions to a newly provisioned SSO user. Verify the admin
  can sign in through SSO before switching. API keys remain available in either mode.

### Database

By default, SQLite is used as the database. For more sophisticated setups, PostgreSQL is supported.
To use PostgreSQL, set `db_uri` or the `GOSSEBIT_DB_URI` environment variable to something like:

```txt
postgres://user:password@host:5432/db_name
```

### Artifact Storage

The software packages managed by gooseBit are either stored on the local filesystem (`artifacts_dir` setting) or an S3-compatible object storage.

## Assumptions

- Devices use [SWUpdate](https://swupdate.org) or [RAUC](https://rauc.io) + [RAUC hawkBit Updater](https://rauc-hawkbit-updater.readthedocs.io) for managing software updates.
- Devices send certain attributes (`sw_version`, `hw_boardname`, `hw_revision`).
- Semantic versions are used.

## Features

### Device Registry

When a device connects to gooseBit for the first time, it is automatically added to the device registry. The server will then request the device's configuration data, including:

- `hw_boardname` and `hw_revision`: Used to match compatible software.
- `sw_version`: Indicates the currently installed software version.

The registry tracks each device's status, including the last online timestamp, installed software version, update state, and more.

### Software Repository

Software packages (`*.swu`/`*.raucb` files) can be hosted directly on the gooseBit server or on an external server. gooseBit parses the software metadata to determine compatibility with specific hardware models and revisions.

Each software package has an update timeout in seconds that is set when the package is uploaded (default: the `default_update_timeout` setting, 600). If a device with a running update does not contact the server for longer than this timeout, its state changes from `Running` to `Timeout`. This counts as a failure in the rollout statistics, and the update is offered again on the device's next poll.

### Device Update Modes

Devices can be configured with different update modes. The default mode is `Rollout`.

#### 1. Manual Update to Specified Software

Assign specific software to a device manually. Once installed, no further updates will be triggered.

#### 2. Automatic Update to Latest Software

Automatically updates the device to the latest compatible software, based on the reported `hw_boardname` and `hw_revision`. Note: versions are interpreted as [SemVer](https://semver.org) versions.

#### 3. Software Rollout

Rollouts target all devices with a specified "feed" value, ensuring that the assigned software is installed on all matching devices. Rollouts also track success and error rates. A rollout can be created with a maximum number of timeouts: once more of its devices are in the `Timeout` state, the rollout is paused automatically. If multiple rollouts exist for the same feed, the most recent rollout takes precedence.

### Pause Updates

Devices can be pinned to their current software version, preventing any updates from being applied.

### Real-time Update Logs

While updates are in progress, gooseBit captures real-time logs, which are accessible through the device repository.

### Audit Log

Changes made by users through the UI or the API (to devices, software, rollouts and users) are recorded in the audit log, together with the time and the user who made them. Devices add their own events: their registration, changes of the hardware or software version they report, and the progress of their updates.

Users with the `goosebit.audit.read` permission find the log on the Audit page. The history of a single device can be opened from the device list. The log is also available through the API (`GET /api/v1/audit`).

## Development with Poetry

### Initial Setup

Install Poetry as described [here](https://python-poetry.org/docs/#installation).

Then, to install gooseBit's dependencies, run:

```txt
poetry install
```

Initialize the database:

```txt
poetry run aerich upgrade
```

Launch gooseBit:

```txt
poetry run python -m goosebit
```

The service is now available at: [http://localhost:60053](http://localhost:60053)

To serve HTTPS directly with this command, set both `ssl.certfile` and `ssl.keyfile` in
`goosebit.yaml` to your PEM certificate and private key paths.

### Database

Initialize or migrate database:

```txt
poetry run aerich upgrade
```

After a model change create the migration:

```txt
poetry run aerich migrate
```

To seed some sample data (attention: drops all current data) use:

```txt
poetry run generate-sample-data
```

### Code formatting and linting

Code is formatted using different tools

- black and isort for `*.py`
- biomejs for `*.js`, `*.json`
- prettier for `*.html`, `*.md`, `*.yml`, `*.yaml`

Code is linted using different tools as well

- flake8 for `*.py`
- biomejs for `*.js`

Best to have pre-commit install git hooks that run all those tools before a commit:

```txt
poetry run pre-commit install
```

To manually apply the hooks to all files use:

```txt
poetry run pre-commit run --all-files
```

### Testing

Tests are implemented using pytest. You can run all the tests with:

```txt
poetry run pytest
```

To run only the unit tests:

```txt
poetry run pytest tests/unit
```

To run only the end-to-end tests:

```txt
poetry run pytest tests/e2e
```

## Development with Docker (and PostgreSQL)

### Running the Containers

```txt
docker compose -f docker/docker-compose-dev.yml up --build
```

### Applying the Migrations

```txt
docker exec goosebit-dev python -m aerich upgrade
```

### Using the Interactive Debugger

You might need [rlwrap](https://github.com/hanslub42/rlwrap) to fix readline support.

Place `breakpoint()` before the code you want to debug. The server will reload automatically.
Then, connect to remote PDB (when the breakpoint has been hit):

```txt
rlwrap telnet localhost 4444
```

To exit the debugger, press `Ctrl + ]` and then `q`.

## Architecture

### Structure

The structure of gooseBit is as follows:

- `api`: Files for the API.
- `ui`: Files for the UI.
  - `bff`: Backend for frontend API.
  - `static`: Static files.
  - `templates`: Jinja2 formatted templates.
  - `nav`: Navbar handler.
- `updater`: DDI API handler and device update manager.
- `updates`: SWUpdate/RAUC file parsing.
- `auth`: Authentication functions and permission handling.
- `models`: Database models.
- `db`: Database config and initialization.
- `schema`: Pydantic models used for API type hinting.
- `settings`: Settings loader and handler.
- `storage`: Storage for software artifacts.
- `telemetry`: Telemetry data handlers.
- `routes`: Routes for a giving endpoint, including the router.
