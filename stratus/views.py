"""HTTP routes. One blueprint serves the whole application."""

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


# One declaration drives the form, the parameters sent to Keystone, and
# what is re-rendered after a failure.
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
    """Return the credentials as typed, with surrounding whitespace removed."""
    typed = {}
    for field in LOGIN_FORM:
        value = flask.request.form.get(field.name, "")
        typed[field.name] = value if field.secret else value.strip()
    return typed


def _prefilled():
    settings = flask.current_app.config
    return {field.name: settings.get(field.default, "") for field in LOGIN_FORM}


def _onward(destination):
    """Return ``next`` if it points within this application, else the index."""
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
    """``openstack project list --my-projects``.

    Plain ``project list`` requests every project on the cloud and is
    refused to non-administrators. The projects a user can reach are
    those their own token can be scoped to.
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
    """``openstack project show``, on a connection scoped to that project.

    The project is named in the path rather than held as a current
    project in the session, so a page states which project it concerns
    and two may be open at once.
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
    """Return the kinds this cloud offers, and those it does not run.

    Decided from the service catalogue in the token, so it costs no
    request. A cloud without cinder offers no Volumes link. A service
    that is listed but not responding still reaches its own page, where
    the 503 belongs.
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
    """Return the project's name for the breadcrumb, or its id.

    The name comes from the scoped token. No notice is raised if it is
    unavailable: the id is a label, not missing data.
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
    """``openstack <kind> list``, for any kind in the registry."""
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
    """Return one page of a listing and the link to the next.

    openstacksdk follows pagination itself, so a limit must be sent with
    ``paginated=False``. Otherwise drawing fifty rows fetches every row
    the cloud has.

    One row more than the page is requested. Its arrival indicates a
    further page, and it is discarded. Most services will not report a
    total.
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
        # The limit was ignored, as neutron does without the pagination
        # extension. Render everything and offer no next page.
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


# The SDK refuses some requests before sending them, and these carry no
# status code: importing an image that has no disk or container format,
# for one. They concern the resource, not this application.
REFUSED_OUTRIGHT = (
    openstack.exceptions.InvalidRequest,
    openstack.exceptions.DuplicateResource,
    # Raised here rather than by the SDK, where the request cannot be
    # made at all: attaching a floating IP to a server with no port.
    resources.Impossible,
)


def _refusal(failure):
    """Return the message if this is a refusal, otherwise None.

    A form redisplays the refusal beside the fields that caused it. The
    rule for which failures are refusals is the boundary's, so that a
    form and a page word the same 4xx the same way.
    """
    if isinstance(failure, REFUSED_OUTRIGHT):
        return str(failure).strip()
    if errors.was_declined(failure):
        return errors.reason(failure)
    return None


@bp.route("/projects/<project_id>/<kind>/create", methods=["GET", "POST"])
@auth.login_required
def create(project_id, kind):
    """``openstack <kind> create``.

    A static ``create`` segment takes precedence over the ``<item_id>``
    rule in either declaration order, so this shadows nothing.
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
                except openstack.exceptions.SDKException as failure:
                    wrong = _refusal(failure)
                    if wrong is None:
                        raise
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


def _choices(entries, connection, item=None):
    """Return the options for each picker, retrieved from the cloud.

    Treated as an enrichment. A service that does not respond leaves an
    empty picker and a notice, rather than an undrawn page.

    An entry declaring ``options_of`` is asked about the resource being
    acted upon, so that detaching a volume offers the ones attached.
    """

    def ask(entry):
        if entry.options_of is not None:
            return list(entry.options_of(connection, item))
        return list(entry.options(connection))

    return {
        entry.name: errors.optionally(
            lambda chooser=entry: ask(chooser),
            [],
            about=f"the {entry.label.lower()} list",
        )
        for entry in entries
        if entry.kind == "choose"
    }


def _filled_in(entries, offered, keep_blanks=False):
    """Return the submitted values, the attributes to send, and any error.

    Validated here rather than at the service, so a blank required field
    costs no round trip.

    Every field is read even after an error, so the re-rendered form
    retains everything that was entered.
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
                # On an update form a cleared field means unset it, and
                # is sent. On a create form it is omitted.
                attrs[entry.name] = ""
            continue
        if entry.kind == "number":
            # Converted rather than tested first. Every str predicate
            # admits something int() rejects: isdigit() takes a
            # superscript two, isdecimal() takes a run of digits past
            # CPython's 4300-character conversion limit.
            try:
                number = int(given)
            except ValueError:
                number = None
            if number is None or number < entry.minimum:
                complain(
                    f"{entry.label} has to be a whole number, "
                    f"{entry.minimum} or more."
                )
                continue
            attrs[entry.name] = number
        elif entry.kind == "choose":
            # Checked against the offered options. A select element
            # returns whatever the form was edited to contain.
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
    """``openstack <kind> set``, which openstacksdk calls ``update_<kind>``.

    The only place this project follows the SDK's word rather than the
    CLI's. A static ``update`` segment takes precedence over the
    ``<action>`` rule for POST as well as GET.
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
                except openstack.exceptions.SDKException as failure:
                    wrong = _refusal(failure)
                    if wrong is None:
                        raise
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
    """Return the current values, for a form that has not been submitted."""
    return {
        entry.name: "" if getattr(thing, entry.name, None) is None
        else str(getattr(thing, entry.name))
        for entry in entries
    }


@bp.route("/projects/<project_id>/<kind>/<item_id>/<action>", methods=["POST"])
@auth.login_required
def act(project_id, kind, item_id, action):
    """``openstack <kind> <action> <id>``."""
    resource = _kind(kind)
    doing = resource.action(action)
    if doing is None:
        flask.abort(404)
    with errors.scoped(project_id) as connection:
        errors.about(resource.label)
        # Fetched first, as the CLI resolves a name before acting. This
        # gives a 404 for a missing resource and a name for the message.
        found = resource.fetch(connection, item_id)
        named = found.name or item_id
        asked, attrs, wrong = {}, {}, None
        offered = _choices(doing.form, connection, found)
        if doing.form:
            if flask.request.form.get("filled") != doing.name:
                # The action wants values first, as `image import` wants
                # a URL. Collected on a form of its own.
                return _ask_for(doing, resource, project_id, item_id, named,
                                connection, offered, {}, None)
            asked, attrs, wrong = _filled_in(doing.form, offered)
            if wrong is not None:
                return _ask_for(doing, resource, project_id, item_id, named,
                                connection, offered, asked, wrong)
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
            # Values already collected travel through the question, so an
            # action that both asks and confirms does not lose them and
            # send the reader back round.
            # The confirmation names its action, so one cannot be
            # replayed as another.
            return flask.render_template(
                "confirm.html",
                heading=(
                    doing.heading.format(name=named)
                    if doing.heading
                    else f"{doing.label} {named}?"
                ),
                question=doing.confirm.format(name=named),
                verb=doing.name,
                label=doing.label,
                action=here,
                back=back,
                carried=asked,
                filled=doing.name if doing.form else "",
                crumbs=_crumbs(project_id, connection, resource),
            )
        gone = False
        try:
            # The fetched resource rather than its id, as the CLI passes
            # the object it resolved. Some SDK calls read attributes off
            # it: import_image needs the image's disk and container
            # formats.
            doing.perform(connection, found, **attrs)
        except (openstack.exceptions.SDKException, resources.Impossible) as failure:
            said = _refusal(failure)
            if said is None:
                raise
            flask.flash(f"{doing.label} was refused: {said}", "error")
        else:
            flask.flash(doing.done.format(name=named), "done")
            gone = doing.vanishes
    if gone:
        # The resource no longer has a page.
        return flask.redirect(
            flask.url_for("ui.collection", project_id=project_id, kind=kind)
        )
    return flask.redirect(back)


def _ask_for(doing, resource, project_id, item_id, named, connection,
             offered, values, wrong):
    """Render the form an action needs before it can run."""
    return flask.render_template(
        "form.html",
        heading=f"{doing.label}: {named}",
        entries=doing.form,
        label=doing.label,
        action=flask.url_for(
            "ui.act",
            project_id=project_id,
            kind=resource.slug,
            item_id=item_id,
            action=doing.name,
        ),
        values=values,
        offered=offered,
        wrong=wrong,
        filled=doing.name,
        crumbs=_crumbs(project_id, connection, resource),
        project_id=project_id,
        kind=resource.slug,
    )


@bp.route("/projects/<project_id>/<kind>/<item_id>")
@auth.login_required
def item(project_id, kind, item_id):
    """``openstack <kind> show``."""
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
            actions=resource.offered_for(found),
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
