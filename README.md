# Stratus

A lightweight web interface for OpenStack.

Stratus shows you what the `openstack` command-line client shows you, in a
browser. It is built on the same library the CLI uses, `openstacksdk`, and it
deliberately stops where the CLI stops.

## Non-goals

These are design constraints, not a backlog:

- **No features beyond the CLI.** No dashboards, no graphs, no quotas
  summaries, no cost reports, no orchestration of multi-step workflows.
- **No JavaScript.** Every page is server-rendered HTML. There is no build
  step, no bundler and no `node_modules`.
- **No database.** Stratus stores nothing. The only state is your Keystone
  token, in a signed cookie.
- **No plugin system.** Adding a resource means adding a declaration, not
  installing a package.

## Running it locally

Install it, and copy the settings template:

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp stratus/local_settings.py.example stratus/local_settings.py
```

Point `OPENSTACK_HOST` in `stratus/local_settings.py` at your cloud:

```python
OPENSTACK_HOST = "10.0.0.1"
AUTH_URL = f"http://{OPENSTACK_HOST}/identity/v3"
```

`AUTH_URL` is a separate line because where Keystone sits depends on the
deployment. DevStack proxies everything through Apache, so it answers under
`/identity/v3` on port 80, while a cloud running Keystone on its own port
answers at `https://{OPENSTACK_HOST}:5000/v3`. Both are in the template, one
of them commented out. Horizon makes you write this line too.

Then start it:

```sh
.venv/bin/flask --app stratus run
```

Stratus is at <http://127.0.0.1:5000/>, and it asks for the same user name,
password and domain the `openstack` client would. The endpoint only pre-fills
the login form, so you can leave it unset and type it in instead.

## Deploying it

`flask run` is a development server. For anything else, install the package
and point a real one at `stratus.wsgi:application`:

```sh
pip install .
STRATUS_LOCAL_SETTINGS=/etc/stratus.py gunicorn -w 4 stratus.wsgi:application
```

Installed rather than run from a checkout, `local_settings.py` would land
inside site-packages, which is no place for it. `STRATUS_LOCAL_SETTINGS`
points somewhere sensible instead, and unlike the default file a path named
that way must exist.

Two settings matter more once there is a real server in front:

| Setting | Why |
| --- | --- |
| `SESSION_STORE_PATH` | Sessions in files, shared by every worker. Without it they live in one process's memory and a second worker bounces people back to the login form at random |
| `SESSION_COOKIE_SECURE` | Leave it `True`. It is only turned off to run the development server over plain HTTP |

The session files hold Keystone tokens, so the directory is created `0700`
and each record `0600`, and the name from the cookie is hashed before it is
a filename, so nothing a browser sends can reach outside that directory.

Beyond one host, files are not shared either. `sessions.install(app, store)`
takes anything with `read`, `write` and `drop`.

Tests and lint run under tox:

```sh
tox
```

## How it talks to the cloud

Through `openstacksdk`, and through the same part of it the CLI uses. The
command-line client does not build authentication plugins or sessions itself:
it gathers auth parameters and hands them to the SDK's config layer, which
assembles the connection. Stratus does that too, with the login form standing
in for `clouds.yaml` and the environment, both of which it switches off so a
sourced `openrc` cannot quietly override what you typed.

Logging in asks for an *unscoped* token, and that token is the whole of the
session. Each request turns it back into a connection scoped to whatever
project the page is about. Nothing is cached in the process.

### Where the field names differ

Which fields a page shows, and which it leaves out, follows the CLI. What
they are *called* does not always. Before printing a server, the CLI renames
openstacksdk's attributes to the names nova used when half of them lived in
API extensions, so `created_at` reaches a terminal as `created` and
`power_state` as `OS-EXT-STS:power_state`. Those prefixes are fossils and
carrying them into a browser buys nothing, so Stratus keeps the SDK's names.

Values that mean nothing raw are still worked out the way the CLI works them
out: a power state is `Running` rather than `1`, addresses read
`private=10.0.0.5, fd00::5`, and a server with no image says `N/A (booted
from volume)` in those words, because people grep for them. Nested values
render as `key=value` pairs rather than as a Python dictionary, keeping the
empty ones as the CLI keeps them.

## One page at a time

A listing draws `PAGE_SIZE` rows, fifty by default, and offers a next page
when there are more. The link carries whatever narrowed the listing, so
paging through a filtered one stays filtered.

Two things make that work. openstacksdk walks every page of its own accord
unless told otherwise, so asking for a limit also means switching that off;
left alone, drawing fifty rows would fetch the whole cloud. And one row
more than a page is asked for, because its arrival is what says there is a
next page: counting would mean asking the service a question most of them
will not answer.

Where a service ignores the limit, which some neutrons do when the
pagination extension is off, everything it sent is drawn and no next page
is offered, that link having nowhere to go. `PAGE_SIZE = 0` turns paging
off altogether.

## Doing something

A kind declares what the CLI can do to one of its things, and the show page
grows a button for each. Servers have `start`, `stop`, `reboot` and `delete`, which is
`openstack server start|stop|reboot|delete`, the reboot being the soft one
and the delete the unforced one that the CLI sends unless told otherwise.

Every other kind has `delete`, which is all the CLI has for them beyond
creating and setting. Each sends the plain call: the CLI's `--force`,
`--cascade` and the rest stay off unless asked for, and nothing here asks.

Anything that cannot be undone asks first, on a page of its own naming the
thing and saying so. The CLI asks nothing, but a button is easier to hit by
accident than a command is to type. The answer names the verb it is
answering, so a confirmation of one thing is not a confirmation of another,
and afterwards you land on the listing, there being no page left for what
you deleted.

Each one is a POST to `/projects/<id>/<kind>/<id>/<action>`, and like the
CLI it looks the thing up before acting, so a name can be put in the message
afterwards and an id that is not there is a 404 rather than a surprise.

A page reporting something done reloads itself after a few seconds,
`MESSAGE_SECONDS` of them. The cloud is still working when the page is
drawn, so it is out of date immediately and the message describes the past;
one reload shows what came of it and takes the message with it. Nothing
else reloads, and a refusal does not: that is there to be read.

A service refusing a verb is not a failure of this application. Starting a
server that is already running comes back as a 409 with nova's own
explanation, and that is what the page says, next to the thing, rather than
an error page.

### Creating one

Kinds that the CLI can create declare the form for it, and the listing
grows a Create link. Networks, volumes and servers have one.

A field whose answer is an id is a picker, filled from the cloud, because
not having to know a UUID by heart is most of what a form is for. What
comes back is checked against what was offered rather than passed along: a
select is only a suggestion, and the form returns whatever it was edited to
say. A picker whose service will not answer comes back empty with a notice,
like any other lookup, rather than taking the page down.

A field the form already knows is wrong does not trouble the cloud: a
blank that is needed, or a size that is not a whole number, comes straight
back. Everything typed comes back with it, including the parts that were
fine, so nothing has to be entered twice. A service refusing the request
lands on the same form, in the service's own words.

### Updating one

`openstack <kind> set`, which the SDK calls `update_<kind>`, is the same
form the other way round: it opens
showing how things already are, and saves through the SDK's `update_*`,
which takes the same attributes as a create. Each kind declares what it
lets you update, which is what its own `set --help` lists: a name and a
description for most, a name alone for an image, a description alone for
a flavor.

A box emptied here means unset it, and goes as an empty value. The same
box emptied on a create form means leave it out and let the service
decide. The two forms share everything else.

### Proving a form came from here

Every POST carries a token the session knows, checked before anything runs.
A browser attaches its cookies to whatever request it makes, including one
another site provoked, so a session alone proves nothing about who drew the
form. `SameSite=Lax` refuses that request too, but it is one header resting
on one browser's reading of it.

The token does not survive a login: a new session keeps nothing from the one
before it.

## Narrowing a listing

Each kind declares the filters the CLI has for it, and a listing page puts
them in a form. They are query parameters, so a filtered listing is a URL
worth keeping:

```
/projects/<id>/servers?name=plum&status=ACTIVE
/projects/<id>/servers?all_projects=1
```

Only declared filters reach the cloud. A parameter nobody declared is
dropped rather than forwarded, so an address bar cannot hand arbitrary
keywords to the SDK.

`--all-projects` exists where the CLI has it, which is servers and volumes,
and not where it does not: glance and neutron have no such flag. Turning it
on for servers adds a Project ID column, as `server list --all-projects`
does, and for volumes adds nothing, as `volume list --all-projects` also
does. Flavors take no filters, because `flavor list` has none.

## Where the token lives

Not in the browser. Flask's default session signs its cookie but does not
encrypt it, so anything put there is readable by whoever holds the browser,
and a Keystone token is a bearer credential: reading one is enough to act as
that user until it expires. So the cookie carries an unguessable name and
nothing else, and the session it names is held here.

The store is an expiring dict in the process. A record is dropped when its
token expires or when `PERMANENT_SESSION_LIFETIME` runs out, whichever comes
first, and logging out drops it immediately. Logging in takes a new name, so
a name planted in a browser beforehand cannot become a logged-in one.

**One process only.** An in-memory store is not shared, so behind `gunicorn
-w 4`, or more than one host, a session would be found only by the worker
that created it. `sessions.install(app, store)` takes anything with `read`,
`write` and `drop`; point it at memcached or Redis before running more than
one worker.

The cookie is `HttpOnly`, `SameSite=Lax` and `Secure`. That last one means it
will not travel over plain HTTP, so a development server on
`http://127.0.0.1` needs `SESSION_COOKIE_SECURE = False` in
`local_settings.py`, and nothing else ever should.

## When the cloud misbehaves

Clouds fail in ways that are nobody's bug, and `stratus/errors.py` is the one
place that decides what each failure looks like:

| What happened | What you get |
| --- | --- |
| The token aged out | Logged out, back to the login form |
| Denied, or not there | A plain 404, saying no more than that |
| A service is missing or silent | 503 naming that service, rest of the site standing |
| Anything else | 500, and a request id to find the traceback by |

The last row is what a deployment does. Under `flask run --debug` the failure
is logged under its id and then re-raised, so the interactive debugger gets
the one thing you started that server to see.

A refusal and an absence answer alike on purpose, so that nobody can map what
exists by reading which of the two comes back.

A project page offers only the kinds of thing the cloud actually runs. It
decides from the service catalogue the token already carries, so a cloud
without cinder shows no Volumes link rather than a link to a 503, and
deciding costs no requests. A service that is listed but silent is a
different matter and still gets as far as its own page.

One service falling over takes down only the pages that need it.

Beyond that, every page has exactly one call it cannot do without, the list
or the show it is named after. Anything else it asks for is an *enrichment*,
declared as `enrich` on the resource: a name to print where an id would do,
the projects allowed a private flavor. Enrichments are wrapped rather than
trusted, so a resource that declares one does not also have to remember to
forgive it.

When one fails the page still draws, with an id where the name would have
been, and it says so: a blank left by a failure looks exactly like a blank
that is the truth, so the page carries a line naming what it could not find
out. The same goes to the log as a warning, with the request id. The side
lookups are forgiving too: a server list still draws when glance cannot be
reached, showing image ids in place of names, and a volume list still draws
when nova cannot be reached, showing server ids in place of names.

## Settings

Three layers, each overriding the one before:

| Layer | For |
| --- | --- |
| `stratus/config.py` | Defaults, so Stratus starts with no setup at all |
| `stratus/local_settings.py` | One deployment. Plain Python, names in capitals |
| `STRATUS_*` environment | One run, for instance `STRATUS_AUTH_URL=...` |

The middle layer is not in version control, as in Horizon. Set
`STRATUS_LOCAL_SETTINGS` to read it from somewhere other than the package
directory; unlike the default file, a path named that way must exist, because
a typo there is a mistake rather than a cloud nobody meant to configure.

Nothing is read from `OS_*` variables or `clouds.yaml`.

## Status

Early. Stratus can log in, list the projects an account can reach, and list
and show ten kinds of thing in one of them: servers, images, networks,
flavors, volumes, keypairs, security groups, subnets, ports and floating
IPs.

Each kind of resource is a declaration in `stratus/resources.py` saying what
the CLI prints for it and how to fetch it, and one pair of routes renders
them all. Adding volumes or flavors means adding a declaration, not a page.

A project is named in the path, as in `/projects/<id>`, rather than being a
current project held in the session. That follows the CLI, where scope is an
argument to each command rather than a mode you switch into, and it means a
page says which project it is about and two of them can be open at once.

## License

MIT, see `LICENSE`.
