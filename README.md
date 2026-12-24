# Stratus

A lightweight web interface for OpenStack.

Stratus presents in a browser what the `openstack` command-line client
presents in a terminal. It uses the same library, `openstacksdk`, and stops
where the CLI stops.

## Non-goals

These are design constraints, not a backlog.

- **No features beyond the CLI.** No dashboards, graphs, quota summaries,
  cost reports or multi-step workflows.
- **No JavaScript.** Every page is server-rendered HTML. No build step, no
  bundler, no `node_modules`.
- **No database.** The only stored state is the session, which holds a
  Keystone token and expires with it.
- **No plugin system.** A new kind of resource is a declaration, not a
  package.

## Running it locally

Install the dependencies and copy the settings template:

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp stratus/local_settings.py.example stratus/local_settings.py
```

Set `OPENSTACK_HOST` in `stratus/local_settings.py`:

```python
OPENSTACK_HOST = "10.0.0.1"
AUTH_URL = f"http://{OPENSTACK_HOST}/identity/v3"
```

`AUTH_URL` is a separate setting because the Keystone endpoint depends on
the deployment. DevStack proxies it through Apache at `/identity/v3` on port
80. A cloud running Keystone on its own port answers at
`https://{OPENSTACK_HOST}:5000/v3`. Both forms are in the template. Horizon
requires the same line.

Start the development server:

```sh
.venv/bin/flask --app stratus run
```

Stratus listens on <http://127.0.0.1:5000/> and asks for the user name,
password and domain that the `openstack` client uses. The endpoint only
pre-fills the login form and may be left unset.

## Deploying it

`flask run` is a development server. In production, install the package and
run a WSGI server against `stratus.wsgi:application`:

```sh
pip install .
STRATUS_LOCAL_SETTINGS=/etc/stratus.py gunicorn -w 4 stratus.wsgi:application
```

When the package is installed, `local_settings.py` would be written inside
site-packages. Use `STRATUS_LOCAL_SETTINGS` instead. Unlike the default
file, a path given this way must exist.

Two settings matter in production:

| Setting | Effect |
| --- | --- |
| `SESSION_STORE_PATH` | Keeps sessions in files shared by every worker. Without it, sessions are held in one process and a second worker returns users to the login form |
| `SESSION_COOKIE_SECURE` | Leave `True`. Disable only for a development server over HTTP |

Session files contain Keystone tokens. The directory is created `0700` and
each record `0600`, and the name from the cookie is hashed before use as a
filename, so a browser cannot direct a read outside the directory.

Files are shared within one host only. `sessions.install(app, store)` accepts
anything with `read`, `write` and `drop`.

Run the tests and the linter with tox:

```sh
tox
```

## Settings

Three layers, each overriding the previous one:

| Layer | Scope |
| --- | --- |
| `stratus/config.py` | Defaults. Stratus starts with no configuration |
| `stratus/local_settings.py` | One deployment. Plain Python, names in capitals |
| `STRATUS_*` environment | One run, for example `STRATUS_AUTH_URL=...` |

The middle layer is not in version control, as in Horizon. Nothing is read
from `OS_*` variables or `clouds.yaml`.

## How it reaches the cloud

Stratus passes authentication parameters to the openstacksdk config layer,
which builds the connection. This is what python-openstackclient does. The
login form replaces `clouds.yaml` and the environment, both of which are
disabled, so a sourced `openrc` cannot override the form.

Logging in obtains an unscoped token. Each request builds from it a
connection scoped to the project named in the path. Nothing is cached.

A project is identified in the path, as `/projects/<id>`, rather than held
as a current project in the session. This follows the CLI, where scope is an
argument to each command. Two projects may be open at once.

## Kinds of resource

Eleven kinds: servers, images, networks, flavors, volumes, keypairs,
security groups, security group rules, subnets, ports and floating IPs.

Each is a declaration in `stratus/resources.py` giving the columns of its
listing, the fields of its show page, the filters it accepts and the
operations it supports. One pair of routes renders them all.

A project page offers only the kinds the cloud runs, decided from the
service catalogue in the token at no cost in requests. A cloud without
cinder shows no Volumes link.

### Field names

Which fields a page shows follows the CLI. What they are called does not
always. Before printing a server, the CLI renames openstacksdk attributes to
the names nova used when they were API extensions, so `created_at` prints as
`created` and `power_state` as `OS-EXT-STS:power_state`. Stratus keeps the
SDK names.

Values are formatted as the CLI formats them. A power state reads `Running`
rather than `1`, addresses read `private=10.0.0.5, fd00::5`, and a server
with no image reads `N/A (booted from volume)`. Nested values render as
`key=value` pairs, retaining empty ones.

## Listings

A listing draws `PAGE_SIZE` rows, 50 by default, and offers a next page when
more exist. The link retains any filters.

openstacksdk follows pagination itself, so a limit is sent with
`paginated=False`. Otherwise drawing 50 rows fetches every row the cloud
has. One row more than a page is requested: its arrival indicates a further
page. Most services will not report a total.

Where a service ignores the limit, as neutron does without the pagination
extension, every row received is drawn and no next page is offered.
`PAGE_SIZE = 0` disables paging.

### Filters

Each kind declares the filters the CLI provides for it. They are query
parameters, so a filtered listing is a shareable URL:

```
/projects/<id>/servers?name=plum&status=ACTIVE
/projects/<id>/servers?all_projects=1
```

Only declared filters reach the cloud. An undeclared parameter is dropped,
so a URL cannot pass arbitrary keywords to the SDK.

`--all-projects` is offered where the CLI has it, which is servers and
volumes. Glance and neutron have no such flag. For servers it adds a Project
ID column, as `server list --all-projects` does. For volumes it adds no
column, as `volume list --all-projects` also adds none. Flavors accept no
filters, because `flavor list` has none.

The group a rule belongs to is a filter rather than a route, because
`security group rule list` takes it as an optional argument. Naming one
drops the Security Group column, as the CLI drops it: every row would
carry the same value. The CLI also parses `--ethertype` and then never
sends it, so that one is left out rather than copied as a filter that
does nothing.

## Operations

Each kind declares the operations the CLI provides, and the show page
carries a button for each.

| Kind | Operations |
| --- | --- |
| Servers | create, update, delete, start, stop, reboot, pause, suspend, lock, shelve, rescue and their reverses, resize, rebuild, add and remove a floating IP, a volume or a security group |
| Networks, volumes, subnets, ports, security groups | create, update, delete |
| Floating IPs | create, update, delete |
| Flavors | create, update, delete |
| Images | create, update, delete, import from URL |
| Keypairs | create, delete. The CLI has no `keypair set` |
| Security group rules | create, delete. The CLI has no `security group rule set` |

Each operation is a POST to `/projects/<id>/<kind>/<id>/<action>`. As the
CLI resolves a name before acting, the resource is fetched first, so a
missing id returns 404 and the message can name the resource.

Every call is the plain one. The CLI's `--force`, `--cascade` and `--hard`
default to off and are not sent, and so are `server lock --reason` and
`server rescue --image`.

A verb is offered whatever state the resource is in, as the CLI offers
it, and the service explains any it will not do: pressing Rescue on a
shelved server reports nova's own "Cannot 'rescue' instance while it is
in vm_state shelved_offloaded". The exception is a verb that ends a
state rather than standing on its own. Confirming or reverting a resize
appears only while the server is in `VERIFY_RESIZE`, because outside it
there is nothing to end. Those verbs declare `when` on the action; the
route still answers, since nova decides.

A rebuild with no image chosen uses the image the server already runs,
as `server rebuild` does with no `--image`. A server booted from a
volume runs no image, so it is asked for one rather than guessed at,
which is also where the CLI stops.

### Attaching one resource to another

`server add floating ip`, `add volume` and `add security group`, and the
three that undo them, each take a resource of another kind. The form
offers the candidates rather than asking for an id, and which candidates
depends on the direction: attaching offers what is free, detaching offers
what the server already has. A picker whose options depend on the
resource being acted upon declares `options_of` in place of `options`,
and is asked about that resource.

Adding a security group offers ids, because the groups are listed and
neutron allows two of them the same name. Removing one offers names,
because nova sends the server's groups with no ids. Nova's field accepts
either. The picker is narrowed to the project, unlike the listing:
neutron shows an administrator every project's groups, most clouds call
one of them default, and only a group in the server's own project can be
added anyway.

A server may have several ports and only some of them reach an external
network. Attaching a floating IP tries each in turn and keeps the first
neutron accepts, as `server add floating ip` does. A server with no port
at all is told so without the request being made.

Where no port is accepted, neutron's own wording is shown, naming the
network and the subnet that cannot reach it. That 404 is one of the few
not treated as an absence, because both the server and the address were
chosen from this project and the refusal concerns the route between
them. The CLI prints the same explanation.

An operation that cannot be undone asks first, on a page naming the
resource. The CLI does not confirm, but a button is easier to press by
accident than a command is to type. The confirmation names its action, so
one cannot be replayed as another. After a delete the browser returns to the
listing.

The question is headed by the verb and the resource, as "Delete plum?".
A verb taking something else sets its own heading, because "Remove
volume plum?" reads as though the volume were called plum.

A service refusing an operation is not an application failure. Any 4xx
other than 401, 403 and 404 is the service explaining why it will not do
the thing: a conflicting state, a malformed value, a quota reached. The
page shows that explanation beside the resource or on the form.

A page reporting a completed operation reloads itself after
`MESSAGE_SECONDS`. The operation is still in progress when the page is
drawn, so one reload shows the result and clears the message. Pages carrying
a refusal do not reload.

### Creating and updating

Kinds the CLI can create declare a form, and the listing carries a Create
link. A field whose value is an id is a picker filled from the cloud. The
submitted value is checked against the options offered, because a select
element returns whatever the form was edited to contain.

A floating IP has no name, so its form asks only for the network to
allocate from, which is the CLI's one required argument. A subnet asks for
an IP version as well as a range, as the CLI does, defaulting to neither.

`openstack <kind> set`, which the SDK calls `update_<kind>`, uses the same
form, opened with the current values. Each kind declares what its own
`set --help` lists: a name and a description for most, a name alone for an
image, a description alone for a flavor.

A cleared field on an update form means unset, and is sent as an empty
value. A cleared field on a create form is omitted.

An action may ask for values before it runs, on a form of its own.
`openstack image import --method web-download --uri` is the only one so
far. Creating an image makes a queued record holding no data, as
`image create` without `--file` does; importing then has glance fetch the
data from a URL. No image data passes through this application.

The record is created through the SDK's resource layer rather than
`create_image`. That convenience method tests the submitted name against
the filesystem when no file is given, and uploads the file if one is
there, so an image named `/etc/passwd` would read that file.

A security group rule is the one kind whose create fills in values the
form left blank, because `security group rule create` fills in the same
ones: the direction defaults to ingress, the ethertype follows the
protocol, and a rule naming no remote end gets the prefix that allows
every address. A protocol of `any` is sent as no protocol, which is how
neutron spells it.

A value the form can reject does not reach the cloud. A missing required
field, or a size that is not a whole number, returns to the form with
everything else that was entered.

### Cross-site request forgery

Every POST carries a token held in the session, checked before anything
runs. A browser sends its cookies with any request, including one another
site triggered, so a session cookie alone proves nothing about the origin of
a form. `SameSite=Lax` blocks the same attack but depends on the browser
honouring it.

The token does not survive a login. A new session retains nothing from the
previous one.

Drawing the login form mints a token, so an anonymous visitor leaves a
session record. Those are kept for `ANONYMOUS_SESSION_LIFETIME`, an hour,
rather than the full session lifetime, so unauthenticated traffic cannot
fill the store.

## Sessions

Flask signs its session cookie but does not encrypt it, so anything stored
there is readable in the browser. A Keystone token is a bearer credential
and must not be.

The cookie holds an unguessable name. The session is kept on the server and
is dropped when its token expires, when `PERMANENT_SESSION_LIFETIME` is
reached, or at logout. A name is checked against the shape this module
mints before it reaches the store, because the store is replaceable and a
name carrying a space or a slash means something to memcached or to a
filesystem. Logging in assigns a new name, so a name planted in a
browser beforehand cannot become an authenticated one.

The cookie is `HttpOnly`, `SameSite=Lax` and `Secure`. A development server
over HTTP needs `SESSION_COOKIE_SECURE = False` in `local_settings.py`.

## Failures

`stratus/errors.py` maps every cloud failure to a response:

| Failure | Response |
| --- | --- |
| Expired token | Logged out, returned to the login form |
| Denied or absent | 404, with no further detail |
| Service missing or not responding | 503 naming the service. Other pages are unaffected |
| Anything else | 500, with a request id recorded in the log |

A refusal and an absence return the same response, so the difference between
them cannot be used to discover what exists.

The last row describes a deployment. Under `flask run --debug` the failure
is logged under its id and re-raised, so the interactive debugger receives
it.

### Enrichments

Every page has one call it requires: the list or show it is named after. Any
further lookup is an *enrichment*, declared as `enrich` on the resource, and
may fail without failing the page. A server listing still renders when
glance cannot be reached, showing image ids in place of names. A volume
listing still renders when nova cannot be reached, showing server ids.

A blank caused by a failure is indistinguishable from a blank value, so the
page names what it could not retrieve, and the same is written to the log as
a warning with the request id.

## License

MIT, see `LICENSE`.
