"""Routes. One blueprint, because there is only ever going to be one."""

import typing

import flask
import openstack.exceptions

from . import auth, errors, fields, resources

bp = flask.Blueprint("ui", __name__)


class Field(typing.NamedTuple):
    """One input on the login form."""

    name: str
    label: str
    kind: str = "text"
    default: str = ""  # name of the config setting that pre-fills it
    hint: str = ""

    @property
    def secret(self):
        return self.kind == "password"


# The form, the parameters sent to Keystone and what gets re-rendered after a
# failure are all this one declaration, so they cannot drift apart.
LOGIN_FORM = (
    Field(
        "auth_url",
        "Identity endpoint",
        kind="url",
        default="AUTH_URL",
        hint="https://keystone.example.com:5000/v3",
    ),
    Field("username", "User name"),
    Field("password", "Password", kind="password"),
    Field("user_domain_name", "Domain", default="USER_DOMAIN_NAME"),
)


def _submitted():
    """Credentials as typed, with the stray whitespace of a paste removed."""
    typed = {}
    for field in LOGIN_FORM:
        value = flask.request.form.get(field.name, "")
        typed[field.name] = value if field.secret else value.strip()
    return typed


def _prefilled():
    settings = flask.current_app.config
    return {field.name: settings.get(field.default, "") for field in LOGIN_FORM}


def _onward(destination):
    """Follow a ``next`` only where it stays inside Stratus."""
    looks_internal = destination and destination.startswith("/")
    looks_absolute = destination and destination.startswith("//")
    if looks_internal and not looks_absolute:
        return destination
    return flask.url_for("ui.index")


@bp.route("/")
@auth.login_required
def index():
    return flask.redirect(flask.url_for("ui.projects"))


@bp.route("/projects")
@auth.login_required
def projects():
    """`openstack project list --my-projects`.

    Plain `project list` asks for every project on the cloud and is refused
    anyone who is not an administrator. The projects a user can actually
    reach are the ones their own token can be scoped to, which is the same
    set the CLI reaches for with --my-projects.
    """
    errors.about("identity")
    connection = auth.connection()
    mine = connection.identity.user_projects(connection.session.get_user_id())
    rows = fields.rows_of(
        mine,
        resources.PROJECT_LIST,
        link=lambda found: flask.url_for("ui.project", project_id=found.id),
    )
    return flask.render_template(
        "projects.html",
        columns=resources.PROJECT_LIST,
        rows=rows,
        empty="No projects this account can reach.",
    )


@bp.route("/projects/<project_id>")
@auth.login_required
def project(project_id):
    """`openstack project show`, on a connection scoped to that project.

    The project is named in the path rather than remembered as a current
    one, so that a page says which project it is about the way a CLI
    invocation does, and two of them can be open at once.
    """
    errors.about("identity")
    with errors.scoped(project_id) as connection:
        found = connection.identity.get_project(project_id)
        offered, absent = _what_this_cloud_runs(project_id, connection)
        return flask.render_template(
            "detail.html",
            heading=found.name,
            crumbs=[("Projects", flask.url_for("ui.projects"))],
            holds=offered,
            absent=absent,
            fields=fields.pairs_of(found, resources.PROJECT_SHOW),
        )


def _what_this_cloud_runs(project_id, connection):
    """Which kinds are worth linking to, and which the cloud does not run.

    Decided from the catalogue the token already carries, so that a cloud
    without cinder offers no Volumes link rather than a link to a 503, and
    so that deciding it costs no requests. A service that is listed but
    unwell still gets as far as its own page, which is where it belongs:
    neutron being down is neutron's problem and not the servers page's.
    """
    catalogue = resources.catalogue_of(connection)
    offered, absent = [], []
    for slug, resource in resources.CATALOGUE.items():
        if resource.offered_by(catalogue):
            offered.append(
                (
                    resource.heading,
                    flask.url_for("ui.collection", project_id=project_id, kind=slug),
                )
            )
        else:
            absent.append((resource.heading, resource.excuse))
    return offered, absent


def _project_label(project_id, connection):
    """What to call the project in the trail.

    Its name, which the scoped token already carries, falling back to the
    id if the token somehow cannot say. No banner for that: the id is
    what the address bar shows anyway, so it is a label, not a gap.
    """
    named = errors.optionally(lambda: auth.project_name(connection), None)
    return named or project_id


def _kind(slug):
    resource = resources.CATALOGUE.get(slug)
    if resource is None:
        flask.abort(404)
    return resource


def _crumbs(project_id, connection, resource=None):
    trail = [
        ("Projects", flask.url_for("ui.projects")),
        (
            _project_label(project_id, connection),
            flask.url_for("ui.project", project_id=project_id),
        ),
    ]
    if resource is not None:
        trail.append(
            (
                resource.heading,
                flask.url_for("ui.collection", project_id=project_id, kind=resource.slug),
            )
        )
    return trail


@bp.route("/projects/<project_id>/<kind>")
@auth.login_required
def collection(project_id, kind):
    """`openstack <kind> list`, for whichever kind the registry knows."""
    resource = _kind(kind)
    with errors.scoped(project_id) as connection:
        # Scoping is behind us, so the service in question is now its own.
        errors.about(resource.label)
        query = resource.query_from(flask.request.args)
        found, onward = _one_page(resource, connection, query)
        columns = resource.columns_for(resource.extras(connection, found), query)
        rows = fields.rows_of(
            found,
            columns,
            link=lambda item: flask.url_for(
                "ui.item", project_id=project_id, kind=kind, item_id=item.id
            ),
        )
        return flask.render_template(
            "collection.html",
            heading=resource.heading,
            crumbs=_crumbs(project_id, connection),
            columns=columns,
            rows=rows,
            empty=resource.empty,
            resource=resource,
            creatable=resource.creatable,
            project_id=project_id,
            kind=kind,
            given=flask.request.args,
            onward=onward,
            started=bool(flask.request.args.get("marker")),
            here=flask.url_for("ui.collection", project_id=project_id, kind=kind),
        )


def _one_page(resource, connection, query):
    """One page of a listing, and where the next one starts.

    openstacksdk walks every page of its own accord, which for a cloud
    of any size means fetching the lot to draw fifty rows. Asking for a
    limit means also telling it to stop doing that.

    One more row than the page is asked for: if it arrives, there is a
    next page, and the spare is dropped rather than shown. That beats
    asking the service how many there are in total, which most of them
    will not say.
    """
    size = flask.current_app.config["PAGE_SIZE"]
    if not size:
        return resource.ordered(list(resource.index(connection, **query))), None

    asked = dict(query, limit=size + 1, paginated=False)
    marker = flask.request.args.get("marker")
    if marker:
        asked["marker"] = marker
    found = list(resource.index(connection, **asked))

    if len(found) > size + 1:
        # The limit was ignored, which some neutrons do when the
        # pagination extension is off. Show what came rather than
        # offer a next page that would never move.
        return resource.ordered(found), None

    more, found = len(found) > size, found[:size]
    onward = None
    if more and found:
        onward = flask.url_for(
            flask.request.endpoint,
            **flask.request.view_args,
            **{k: v for k, v in flask.request.args.items() if k != "marker"},
            marker=found[-1].id,
        )
    return resource.ordered(found), onward


# What a service says when an action does not apply: starting a server
# that is already running, rebooting one that is building. The CLI prints
# the reason and stops; a 500 would be a lie about whose fault it is.
REFUSALS = (400, 409)


@bp.route("/projects/<project_id>/<kind>/create", methods=["GET", "POST"])
@auth.login_required
def create(project_id, kind):
    """`openstack <kind> create`.

    A static `create` beats the `<item_id>` rule whichever order the two
    are declared in, so this shadows nothing, short of a thing whose id
    is the word create, which no service hands out.
    """
    resource = _kind(kind)
    if not resource.creatable:
        flask.abort(404)
    with errors.scoped(project_id) as connection:
        errors.about(resource.label)
        offered = _choices(resource.create_form, connection)
        typed, wrong = {}, None
        if flask.request.method == "POST":
            typed, attrs, wrong = _filled_in(resource.create_form, offered)
            if wrong is None:
                try:
                    made = resource.create(connection, **attrs)
                except openstack.exceptions.HttpException as refused:
                    if refused.status_code not in REFUSALS:
                        raise
                    wrong = _reason(refused)
                else:
                    flask.flash(f"Creating {made.name or made.id}.", "done")
                    return flask.redirect(
                        flask.url_for(
                            "ui.item",
                            project_id=project_id,
                            kind=kind,
                            item_id=made.id,
                        )
                    )
        return flask.render_template(
            "form.html",
            heading=f"New {resource.heading.lower().rstrip('s')}",
            entries=resource.create_form,
            label="Create",
            action=flask.url_for("ui.create", project_id=project_id, kind=kind),
            values=typed,
            offered=offered,
            wrong=wrong,
            crumbs=_crumbs(project_id, connection, resource),
            project_id=project_id,
            kind=kind,
        )


def _choices(entries, connection):
    """What each picker can offer, asked of the cloud.

    Forgiven when a service will not answer, like any other enrichment:
    an empty picker and a notice saying why beats a page that will not
    draw. A required field left empty then says so in the ordinary way.
    """
    return {
        entry.name: errors.optionally(
            lambda chooser=entry: list(chooser.options(connection)),
            [],
            about=f"the {entry.label.lower()} list",
        )
        for entry in entries
        if entry.kind == "choose"
    }


def _filled_in(entries, offered, keep_blanks=False):
    """What the form said, what to send, and the first thing wrong.

    Checked here rather than left to the service, because a blank
    required field is a question for the person at the form, and a round
    trip to be told so is a round trip wasted.

    Every field is read even once something is wrong, so that what comes
    back has everything that was typed in it. Stopping at the first
    complaint would make the reader fill the form in twice.
    """
    shown, attrs, wrong = {}, {}, None

    def complain(about):
        nonlocal wrong
        wrong = wrong or about

    for entry in entries:
        given = (flask.request.form.get(entry.name) or "").strip()
        shown[entry.name] = given
        if not given:
            if entry.required:
                complain(f"{entry.label} is needed.")
            elif keep_blanks:
                # Emptying a box on a set form means clear it, which is
                # a thing to send. On a create form it means leave it
                # out and let the service choose.
                attrs[entry.name] = ""
            continue
        if entry.kind == "number":
            if not given.isdigit() or int(given) < 1:
                complain(f"{entry.label} has to be a whole number above zero.")
                continue
            attrs[entry.name] = int(given)
        elif entry.kind == "choose":
            # Checked against what was offered rather than passed along,
            # because a select is only a suggestion: the form comes back
            # saying whatever it was edited to say.
            if given not in {value for value, _ in offered.get(entry.name, ())}:
                complain(f"{entry.label} is not one of the choices.")
                continue
            attrs[entry.name] = entry.shape(given) if entry.shape else given
        else:
            attrs[entry.name] = entry.shape(given) if entry.shape else given
    return shown, attrs, wrong


@bp.route("/projects/<project_id>/<kind>/<item_id>/update", methods=["GET", "POST"])
@auth.login_required
def update(project_id, kind, item_id):
    """`openstack <kind> set`, which openstacksdk calls update_<kind>.

    The one place the word here follows the SDK rather than the CLI:
    `set` reads badly on a button and as an attribute. A static
    `update` beats the `<action>` rule for POST as well as GET, so
    pressing Stop still stops.
    """
    resource = _kind(kind)
    if not resource.updatable:
        flask.abort(404)
    with errors.scoped(project_id) as connection:
        errors.about(resource.label)
        found = resource.fetch(connection, item_id)
        offered = _choices(resource.update_form, connection)
        typed, wrong = _as_it_stands(resource.update_form, found), None
        if flask.request.method == "POST":
            typed, attrs, wrong = _filled_in(
                resource.update_form, offered, keep_blanks=True
            )
            if wrong is None:
                try:
                    resource.update(connection, item_id, **attrs)
                except openstack.exceptions.HttpException as refused:
                    if refused.status_code not in REFUSALS:
                        raise
                    wrong = _reason(refused)
                else:
                    flask.flash(f"Updating {found.name or item_id}.", "done")
                    return flask.redirect(
                        flask.url_for(
                            "ui.item",
                            project_id=project_id,
                            kind=kind,
                            item_id=item_id,
                        )
                    )
        return flask.render_template(
            "form.html",
            heading=f"Update {found.name or item_id}",
            entries=resource.update_form,
            label="Update",
            action=flask.url_for(
                "ui.update", project_id=project_id, kind=kind, item_id=item_id
            ),
            values=typed,
            offered=offered,
            wrong=wrong,
            crumbs=_crumbs(project_id, connection, resource),
            project_id=project_id,
            kind=kind,
        )


def _as_it_stands(entries, thing):
    """What the form shows before anybody touches it: how things are."""
    return {
        entry.name: "" if getattr(thing, entry.name, None) is None
        else str(getattr(thing, entry.name))
        for entry in entries
    }


@bp.route("/projects/<project_id>/<kind>/<item_id>/<action>", methods=["POST"])
@auth.login_required
def act(project_id, kind, item_id, action):
    """`openstack <kind> <action> <id>`."""
    resource = _kind(kind)
    doing = resource.action(action)
    if doing is None:
        flask.abort(404)
    with errors.scoped(project_id) as connection:
        errors.about(resource.label)
        # Fetched before acted on, as the CLI resolves a name first: it
        # gives a 404 for something that is not there, and a name to put
        # in the message afterwards.
        found = resource.fetch(connection, item_id)
        named = found.name or item_id
        here = flask.url_for(
            "ui.act",
            project_id=project_id,
            kind=kind,
            item_id=item_id,
            action=action,
        )
        back = flask.url_for(
            "ui.item", project_id=project_id, kind=kind, item_id=item_id
        )
        if doing.confirm and flask.request.form.get("confirmed") != doing.name:
            # Named rather than merely ticked, so that a confirmation of
            # one thing cannot be replayed as a confirmation of another.
            return flask.render_template(
                "confirm.html",
                heading=f"{doing.label} {named}?",
                question=doing.confirm.format(name=named),
                verb=doing.name,
                label=doing.label,
                action=here,
                back=back,
                crumbs=_crumbs(project_id, connection, resource),
            )
        gone = False
        try:
            doing.perform(connection, item_id)
        except openstack.exceptions.HttpException as refused:
            if refused.status_code not in REFUSALS:
                raise
            flask.flash(f"{doing.label} was refused: {_reason(refused)}", "error")
        else:
            flask.flash(doing.done.format(name=named), "done")
            gone = doing.vanishes
    if gone:
        # There is no page for it any more.
        return flask.redirect(
            flask.url_for("ui.collection", project_id=project_id, kind=kind)
        )
    return flask.redirect(back)


def _reason(refused):
    """The service's own words, without the wrapping the SDK adds."""
    return (getattr(refused, "details", "") or str(refused)).strip()


@bp.route("/projects/<project_id>/<kind>/<item_id>")
@auth.login_required
def item(project_id, kind, item_id):
    """`openstack <kind> show`."""
    resource = _kind(kind)
    with errors.scoped(project_id) as connection:
        # Scoping is behind us, so the service in question is now its own.
        errors.about(resource.label)
        found = resource.fetch(connection, item_id)
        return flask.render_template(
            "detail.html",
            heading=found.name or found.id,
            crumbs=_crumbs(project_id, connection, resource),
            fields=resource.details(connection, found),
            actions=resource.actions,
            updatable=resource.updatable,
            project_id=project_id,
            kind=kind,
            item_id=found.id,
        )


@bp.route("/login", methods=["GET", "POST"])
def login():
    values = _prefilled()
    if flask.request.method == "POST":
        values = _submitted()
        try:
            auth.log_in(values)
        except auth.AuthError as refusal:
            flask.flash(str(refusal), "error")
        else:
            return flask.redirect(_onward(flask.request.args.get("next")))
    return flask.render_template("login.html", fields=LOGIN_FORM, values=values)


@bp.route("/logout", methods=["POST"])
def logout():
    auth.log_out()
    return flask.redirect(flask.url_for("ui.login"))
