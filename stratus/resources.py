"""What the CLI prints, written down.

One declaration per kind of thing a project holds, saying which columns a
listing has, which fields a show page has, how to fetch either, and which
service it leans on. A page cannot quietly stop matching the command it is
named after, because the page is the declaration.

The machinery that turns these into rows and pairs lives in fields.py and
knows nothing about OpenStack. What follows is arranged by service, each
with its own constants, its own quirks and the reasons for them.
"""

import typing

import os_service_types

from . import errors
from .fields import Column, containers_in, fields_of, readable, rendered


# Bookkeeping neutron's resources carry that no page wants: a request
# header the SDK keeps on them, and the old name for the project.
NEUTRON_NOISE = frozenset({"if_match", "tenant_id"})


def plainly(skips=frozenset(), ignore_none=False):
    """A show page for a kind whose fields need no special handling."""

    def details(connection, thing):
        shown = fields_of(thing, skips=skips, ignore_none=ignore_none)
        return rendered(shown, containers_in(shown))

    return details


def joined(attribute):
    """A column holding a list or a dict, joined the way a show page does."""
    return lambda thing: readable(getattr(thing, attribute, None))


########################################################################
# Identity: projects
########################################################################

# `openstack project list`
PROJECT_LIST = (Column("ID", "id"), Column("Name", "name"))

# `openstack project show`, in its order, which is alphabetical by the CLI's
# name for the field rather than by the SDK's.
PROJECT_SHOW = (
    Column("description", "description"),
    Column("domain_id", "domain_id"),
    Column("enabled", "is_enabled"),
    Column("id", "id"),
    Column("is_domain", "is_domain"),
    Column("name", "name"),
    Column("options", "options"),
    Column("parent_id", "parent_id"),
    Column("tags", "tags"),
)

########################################################################
# Compute: servers
########################################################################

# What `openstack server list` puts in the Image column for a server booted
# straight from a volume, which therefore has no image. Worth spelling the
# way the CLI spells it, since people grep for it.
NO_IMAGE = "N/A (booted from volume)"

# The power state is a number on the wire and a word in the CLI. Index is
# the number; the gaps are states nova never reports.
POWER_STATES = (
    "NOSTATE",
    "Running",
    "",
    "Paused",
    "Shutdown",
    "",
    "Crashed",
    "Suspended",
)

def power_state(value):
    try:
        return POWER_STATES[value]
    except (IndexError, TypeError):
        return "N/A"

def addresses_of(addresses):
    """The addresses dict, joined the way both list and show join it."""
    return "; ".join(
        "{}={}".format(
            network, ", ".join(a["addr"] for a in entries or () if "addr" in a)
        )
        for network, entries in sorted((addresses or {}).items())
    )

def networks_of(server):
    """The Networks column: ``net=ip, ip; other=ip``, as the CLI joins it."""
    return addresses_of(server.addresses)

def flavor_of(server):
    """The Flavor column.

    Compute embeds the flavor in the server from microversion 2.47, so this
    costs no extra request. Older clouds return only an id, and there the
    column is left as that id rather than fetched one server at a time.
    """
    flavor = server.flavor
    if flavor is None:
        return ""
    return flavor.original_name or flavor.id or ""

def image_names(connection, servers):
    """Map image id to image name for the images these servers came from.

    `openstack server list` shows image names, which compute does not
    return, so they have to be fetched. Only the distinct images actually in
    front of us are asked for: a cloud can hold far more images than a
    project holds servers, so listing them all to find two is the wrong way
    round.
    """
    found = {}
    for identifier in {s.image.id for s in servers if s.image and s.image.id}:
        # One image at a time, so that one deleted since, or one this
        # account may not look at, costs only its own name.
        name = errors.optionally(
            lambda i=identifier: connection.image.get_image(i).name,
            None,
            about="image names",
        )
        if name is not None:
            found[identifier] = name
    return found

def server_list(images, query=()):
    """`openstack server list`, given the image names it needs to print."""

    def image_of(server):
        identifier = server.image.id if server.image else None
        if not identifier:
            return NO_IMAGE
        return images.get(identifier, identifier)

    columns = (
        Column("ID", "id"),
        Column("Name", "name"),
        Column("Status", "status"),
        Column("Networks", networks_of),
        Column("Image", image_of),
        Column("Flavor", flavor_of),
    )
    if dict(query).get("all_projects"):
        # `server list --all-projects` adds it on the end, and only
        # server list does: volume list with the same flag does not.
        columns += (Column("Project ID", "project_id"),)
    return columns

# `openstack server show` prints the whole resource rather than a chosen few
# fields, so it is described by what to leave out rather than what to put in.

# Keys openstacksdk adds for its own convenience, which no API returns.
SERVER_SHOW_SKIPS = frozenset(
    {
        "block_device_mapping",
        # The create-time parameter, not the answer: compute reports what a
        # server actually has in has_config_drive. The CLI renames that one
        # over the top of this one, which amounts to the same thing.
        "config_drive",
        "flavor_id",
        "host",
        "image_id",
        "interface_ip",
        "links",
        "location",
        "max_count",
        "min_count",
        "networks",
        "personality",
        "private_v4",
        "private_v6",
        "public_v4",
        "public_v6",
        "volumes",
    }
)

# Keys worth printing only when the server has them.
SERVER_SHOW_OPTIONAL = frozenset({"admin_password", "fault", "security_groups"})

# Keys the CLI runs through a formatting column before printing. The rest it
# prints as Python renders them, which is why an empty list shows as nothing
# in the tags row and as [] in the server_groups row just below it. Matching
# that means knowing which row is which.
SERVER_SHOW_FORMATTED = frozenset(
    {
        "addresses",
        "attached_volumes",
        "flavor",
        "metadata",
        "scheduler_hints",
        "security_groups",
        "tags",
    }
)

def server_details(connection, server):
    """`openstack server show`."""
    shown = fields_of(server, skips=SERVER_SHOW_SKIPS, optional=SERVER_SHOW_OPTIONAL)

    image = shown.get("image") or {}
    identifier = image.get("id") if isinstance(image, dict) else None
    if identifier:
        name = errors.optionally(
            lambda: connection.image.get_image(identifier).name,
            None,
            about="the image name",
        )
        shown["image"] = f"{name} ({identifier})" if name else identifier
    else:
        shown["image"] = NO_IMAGE

    # Attached volumes are the one place the CLI throws empty keys away,
    # and it drops the SDK's location with them. A volume otherwise arrives
    # with half a dozen blanks that say nothing about the attachment.
    volumes = shown.get("attached_volumes")
    if volumes:
        shown["attached_volumes"] = [
            {
                key: item
                for key, item in volume.items()
                if item is not None and key != "location"
            }
            for volume in volumes
        ]

    shown["addresses"] = addresses_of(shown.get("addresses"))
    if "power_state" in shown:
        shown["power_state"] = power_state(shown["power_state"])

    return rendered(shown, SERVER_SHOW_FORMATTED)

########################################################################
# Compute: flavors
########################################################################

def flavor_access(connection, flavor):
    """Which projects may use a private flavor, or None for a public one.

    Not an attribute of the flavor: nova answers it separately, and the
    CLI only asks when the flavor is private, a public one being open to
    everybody. A refusal leaves the field empty rather than the page.
    """
    if flavor.is_public:
        return None  # the CLI's answer for a flavor open to everybody
    granted = errors.optionally(
        lambda: list(connection.compute.get_flavor_access(flavor.id)),
        None,
        about="which projects may use this flavor",
    )
    if granted is None:
        # Not finding out is not the same as nobody, and None here would
        # be read as the line above. Say nothing instead.
        return ""
    return [
        access.get("tenant_id") if isinstance(access, dict) else access.tenant_id
        for access in granted
    ]

def flavor_details(connection, flavor):
    """`openstack flavor show`."""
    # original_name is the SDK's copy of name, kept for servers that embed
    # a flavor. The CLI hides it and so does this.
    shown = fields_of(flavor, skips={"original_name"})
    shown["access_project_ids"] = flavor_access(connection, flavor)
    return rendered(shown, containers_in(shown))

########################################################################
# Image
########################################################################

# Glance's resource class declares every property an image could carry
# and a real one sets a quarter of them, so the unset are left out.
image_details = plainly(ignore_none=True)

########################################################################
# Network
########################################################################

network_details = plainly(NEUTRON_NOISE)

########################################################################
# Block storage: volumes
########################################################################

def server_names(connection, volumes):
    """Names for the servers these volumes are attached to.

    `volume list` prints a server's name where it has one and its id where
    it does not, and gets the names by listing the project's servers once.
    Skipped entirely when nothing is attached, and forgiven when compute
    will not answer, since an id in the column still says which server.
    """
    if not any(volume.attachments for volume in volumes):
        return {}
    listed = errors.optionally(
        lambda: list(connection.compute.servers()),
        (),
        about="the names of the servers these are attached to",
    )
    return {server.id: server.name for server in listed}

def attached_to(volume, names):
    """The Attached to column, spaced as the CLI spaces it."""
    return "".join(
        "Attached to {} on {} ".format(
            names.get(attachment["server_id"], attachment["server_id"]),
            attachment["device"],
        )
        for attachment in volume.attachments or ()
    )

def volume_list(names, query=()):
    """`openstack volume list`, given the server names it needs to print."""
    return (
        Column("ID", "id"),
        Column("Name", "name"),
        Column("Status", "status"),
        Column("Size", "size"),
        Column("Attached to", lambda volume: attached_to(volume, names)),
    )

# Columns cinder no longer fills in, and ones that only mean anything on
# the way in. The CLI drops the same set, under the API's names for them.
VOLUME_SHOW_SKIPS = frozenset(
    {
        "extended_replication_status",
        "image_id",
        "replication_driver_data",
        "scheduler_hints",
    }
)

VOLUME_SHOW_OPTIONAL = frozenset(
    {"consistency_group_id", "encryption_key_id", "volume_image_metadata"}
)

def volume_details(connection, volume):
    """`openstack volume show`."""
    shown = fields_of(volume, skips=VOLUME_SHOW_SKIPS, optional=VOLUME_SHOW_OPTIONAL)
    return rendered(shown, containers_in(shown))

########################################################################
# The registry
########################################################################

# Clouds name the same service differently depending on their age, so
# volumev3 and block-storage have to come out as one thing before anything
# can be looked up by name. openstacksdk carries this table already.
SERVICE_TYPES = os_service_types.ServiceTypes()

def catalogue_of(connection):
    """The service types this token was told about, or None if unknown.

    Read off the token rather than asked for. The catalogue arrived with
    the scoped token, so this costs nothing, where asking each service
    whether it is there would cost a request per service on every project
    page. It answers "is this service on this cloud", not "is it well":
    one that is listed and silent still gets its own 503.
    """
    catalogue = connection.session.auth.get_access(connection.session).service_catalog
    offered = {
        SERVICE_TYPES.get_service_type(entry["type"]) or entry["type"]
        for entry in catalogue.catalog
    }
    # An empty catalogue means the token never carried one, not that the
    # cloud runs nothing, so say that the question went unanswered.
    return offered or None

class Action(typing.NamedTuple):
    """Something the CLI can do to one of these, and this can too."""

    name: str  # the URL segment, and the verb the CLI uses
    label: str  # what the button says
    perform: typing.Any  # connection, identifier -> None
    done: str  # what to say when it worked, given {name}
    # Set on anything that cannot be undone, in the words to ask in. The
    # CLI asks nothing, but a button is easier to hit by accident than a
    # command is to type, so one page stands between them.
    confirm: str = ""
    # Whether the thing is gone afterwards, and so has no page to go back
    # to.
    vanishes: bool = False


class Entry(typing.NamedTuple):
    """One thing a form asks for in order to create something.

    The name is both the field in the form and the keyword the SDK takes,
    because every create in openstacksdk is **attrs and there is no
    translation worth inventing between the two.
    """

    name: str
    label: str
    kind: str = "text"  # text, number, or choose
    required: bool = False
    hint: str = ""
    # For a choose: connection -> [(value, label)]. The point of a form
    # over a command line is not having to know an id by heart.
    options: typing.Any = None
    # What the service wants, where that is not simply what was chosen.
    shape: typing.Any = None


class Filter(typing.NamedTuple):
    """One way a listing may be narrowed, as the CLI narrows it."""

    name: str  # the key in the query string and on the way to the SDK
    label: str


class Resource(typing.NamedTuple):
    """One kind of thing a project holds, and the two pages showing it."""

    slug: str  # the URL segment, and the plural the CLI uses
    heading: str
    index: typing.Any  # connection -> the items
    fetch: typing.Any  # connection, id -> one item
    columns: typing.Any  # the list columns, or extras -> them
    details: typing.Any  # connection, item -> (label, value) pairs
    empty: str
    # What the CLI lets this listing be narrowed by. Only these reach the
    # SDK: a query parameter nobody declared is dropped rather than
    # forwarded, so the address bar cannot invent arguments for it.
    filters: tuple = ()
    # Whether the CLI has --all-projects for it. Nova and cinder do.
    all_projects: bool = False
    # What may be done to one, beyond looking at it.
    actions: tuple = ()
    # What the create form asks for, empty where the CLI cannot make one.
    create_form: tuple = ()
    # connection, **attrs -> the new thing
    create: typing.Any = None
    # What `openstack <kind> set` may update, and how to send it.
    update_form: tuple = ()
    # connection, identifier, **attrs -> the updated thing
    update: typing.Any = None
    # A second call the listing would like but can do without: names for
    # the ids the primary call returned, mostly. Whatever it gives back
    # is handed to `columns`. It is allowed to fail, and when it does the
    # listing still draws with ids where names would have been.
    enrich: typing.Any = None
    # The service this leans on, spelled as the catalogue spells it, so it
    # can be looked for there and named when it is not answering.
    service: str = "cloud"
    # What to say when the cloud has no such service at all. The generated
    # line is usually enough; set this where a cloud's own wording helps.
    absent: str = ""
    # Set where the CLI sorts a listing itself rather than printing it in
    # the order the service sent. Most do not; `image list` defaults to
    # --sort name:asc and reorders what glance returned.
    sort: typing.Any = None

    @property
    def label(self):
        """The service named for a reader rather than for a catalogue."""
        return self.service.replace("-", " ")

    @property
    def excuse(self):
        return self.absent or f"no {self.label} service on this cloud"

    def offered_by(self, catalogue):
        """Whether this is worth offering, given what the cloud lists.

        A catalogue of None means the question could not be answered, and
        then everything is offered: a page that turns out to be empty is a
        smaller wrong than a page silently withheld.
        """
        return catalogue is None or self.service in catalogue

    def extras(self, connection, items):
        """Whatever the listing wants beyond its primary call.

        Wrapped rather than trusted, so that a resource declaring an
        enrichment does not also have to remember to forgive it. The
        primary call above is the only one allowed to fail the page.
        """
        if self.enrich is None:
            return {}
        return errors.optionally(
            lambda: self.enrich(connection, items),
            {},
            about=f"some {self.heading.lower()} details",
        )

    def columns_for(self, extras, query=()):
        if callable(self.columns):
            return self.columns(extras, dict(query))
        return self.columns

    @property
    def creatable(self):
        return bool(self.create_form and self.create)

    @property
    def updatable(self):
        return bool(self.update_form and self.update)

    def action(self, name):
        for doing in self.actions:
            if doing.name == name:
                return doing
        return None

    def query_from(self, given):
        """The filters this resource understands, as the request gave them.

        Anything undeclared is ignored rather than passed along. The
        alternative is letting a URL hand arbitrary keywords to the SDK.
        """
        query = {}
        for narrowing in self.filters:
            value = (given.get(narrowing.name) or "").strip()
            if value:
                query[narrowing.name] = value
        if self.all_projects and given.get("all_projects"):
            query["all_projects"] = True
        return query

    def ordered(self, items):
        return sorted(items, key=self.sort) if self.sort else items

def flavors_to_choose(connection):
    """`openstack flavor list`, as a picker. Public ones, as the CLI asks."""
    return [(f.id, f.name) for f in connection.compute.flavors(is_public=True)]


def images_to_choose(connection):
    """`openstack image list`, as a picker, in the order that prints."""
    return sorted(
        ((i.id, i.name) for i in connection.image.images()),
        key=lambda pair: str(pair[1]),
    )


def networks_to_choose(connection):
    return [(n.id, n.name) for n in connection.network.networks()]


def deletion(remove, caution):
    """`openstack <kind> delete`, which every one of these kinds has.

    All four services take the plain call: the CLI's --force, --cascade
    and the rest are off unless asked for, and nothing here asks.
    """
    return Action(
        "delete",
        "Delete",
        remove,
        "Deleting {name}.",
        confirm=caution + " This cannot be undone.",
        vanishes=True,
    )


CATALOGUE = {
    resource.slug: resource
    for resource in (
        Resource(
            slug="servers",
            update_form=(
                Entry("name", "Name", required=True),
                Entry("description", "Description"),
            ),
            update=lambda connection, identifier, **attrs: connection.compute.update_server(identifier, **attrs),
            create_form=(
                Entry("name", "Name", required=True),
                Entry(
                    "flavor_id",
                    "Flavor",
                    kind="choose",
                    required=True,
                    options=flavors_to_choose,
                ),
                Entry(
                    # The CLI will take a volume instead, with
                    # --boot-from-volume. This asks for an image.
                    "image_id",
                    "Image",
                    kind="choose",
                    required=True,
                    options=images_to_choose,
                ),
                Entry(
                    "networks",
                    "Network",
                    kind="choose",
                    options=networks_to_choose,
                    # Nova wants a list of attachments, not an id.
                    shape=lambda chosen: [{"uuid": chosen}],
                ),
            ),
            create=lambda connection, **attrs: connection.compute.create_server(
                **attrs
            ),
            filters=(Filter("name", "Name"), Filter("status", "Status")),
            all_projects=True,
            actions=(
                Action(
                    "start",
                    "Start",
                    lambda connection, name: connection.compute.start_server(name),
                    "Starting {name}.",
                ),
                Action(
                    "stop",
                    "Stop",
                    lambda connection, name: connection.compute.stop_server(name),
                    "Stopping {name}.",
                ),
                Action(
                    # SOFT, which is what `server reboot` sends unless it
                    # is told --hard.
                    "reboot",
                    "Reboot",
                    lambda connection, name: connection.compute.reboot_server(
                        name, "SOFT"
                    ),
                    "Rebooting {name}.",
                ),
                deletion(
                    lambda connection, name: connection.compute.delete_server(name),
                    "{name} will be deleted, along with anything on a disk "
                    "that is not a volume.",
                ),
            ),
            service="compute",
            heading="Servers",
            index=lambda connection, **q: connection.compute.servers(**q),
            fetch=lambda connection, name: connection.compute.get_server(name),
            enrich=image_names,
            columns=server_list,
            details=server_details,
            empty="No servers in this project.",
        ),
        Resource(
            slug="images",
            update_form=(Entry("name", "Name", required=True),),
            update=lambda connection, identifier, **attrs: connection.image.update_image(identifier, **attrs),
            actions=(
                deletion(
                    lambda connection, name: connection.image.delete_image(name),
                    "{name} will be deleted. Servers already built from it keep running, but nothing new can be built from it.",
                ),
            ),
            filters=(Filter("name", "Name"), Filter("status", "Status")),
            service="image",
            heading="Images",
            index=lambda connection, **q: connection.image.images(**q),
            fetch=lambda connection, name: connection.image.get_image(name),
            columns=(
                Column("ID", "id"),
                Column("Name", "name"),
                Column("Status", "status"),
            ),
            details=image_details,
            empty="No images this project can see.",
            sort=lambda image: str(image.name),
        ),
        Resource(
            slug="networks",
            update_form=(
                Entry("name", "Name", required=True),
                Entry("description", "Description"),
            ),
            update=lambda connection, identifier, **attrs: connection.network.update_network(identifier, **attrs),
            create_form=(
                Entry("name", "Name", required=True),
                Entry("description", "Description"),
            ),
            create=lambda connection, **attrs: connection.network.create_network(**attrs),
            actions=(
                deletion(
                    lambda connection, name: connection.network.delete_network(name),
                    "{name} will be deleted, and so will anything still attached to it be left without it.",
                ),
            ),
            filters=(Filter("name", "Name"), Filter("status", "Status")),
            service="network",
            heading="Networks",
            index=lambda connection, **q: connection.network.networks(**q),
            fetch=lambda connection, name: connection.network.get_network(name),
            columns=(
                Column("ID", "id"),
                Column("Name", "name"),
                Column("Subnets", lambda net: ", ".join(net.subnet_ids or ())),
            ),
            details=network_details,
            empty="No networks this project can see.",
        ),
        Resource(
            slug="flavors",
            update_form=(Entry("description", "Description"),),
            update=lambda connection, identifier, **attrs: connection.compute.update_flavor(identifier, **attrs),
            actions=(
                deletion(
                    lambda connection, name: connection.compute.delete_flavor(name),
                    "{name} will be deleted. Servers already using it keep running, but nothing new can be built with it.",
                ),
            ),
            service="compute",
            heading="Flavors",
            # is_public=True is what the CLI asks for unless told --all or
            # --private, and it is what nova assumes anyway.
            index=lambda connection, **q: connection.compute.flavors(is_public=True, **q),
            fetch=lambda connection, name: connection.compute.get_flavor(name),
            columns=(
                Column("ID", "id"),
                Column("Name", "name"),
                Column("RAM", "ram"),
                Column("Disk", "disk"),
                Column("Ephemeral", "ephemeral"),
                Column("VCPUs", "vcpus"),
                Column("Is Public", "is_public"),
            ),
            details=flavor_details,
            empty="No flavors this project can use.",
        ),
        Resource(
            slug="volumes",
            update_form=(
                Entry("name", "Name", required=True),
                Entry("description", "Description"),
            ),
            update=lambda connection, identifier, **attrs: connection.block_storage.update_volume(identifier, **attrs),
            create_form=(
                Entry("name", "Name", required=True),
                Entry("size", "Size in GB", kind="number", required=True),
                Entry("description", "Description"),
            ),
            create=lambda connection, **attrs: connection.block_storage.create_volume(**attrs),
            actions=(
                deletion(
                    lambda connection, name: connection.block_storage.delete_volume(name),
                    "{name} will be deleted, and the data on it with it.",
                ),
            ),
            filters=(Filter("name", "Name"), Filter("status", "Status")),
            all_projects=True,
            service="block-storage",
            heading="Volumes",
            index=lambda connection, **q: connection.block_storage.volumes(**q),
            fetch=lambda connection, name: connection.block_storage.get_volume(name),
            enrich=server_names,
            columns=volume_list,
            details=volume_details,
            empty="No volumes in this project.",
        ),
        Resource(
            slug="keypairs",
            heading="Keypairs",
            service="compute",
            # Nova knows a keypair by its name; there is no other id.
            index=lambda connection, **q: connection.compute.keypairs(**q),
            fetch=lambda connection, name: connection.compute.get_keypair(name),
            columns=(
                Column("Name", "name"),
                Column("Fingerprint", "fingerprint"),
                Column("Type", "type"),
            ),
            details=plainly(),
            empty="No keypairs for this account.",
            # `keypair set` does not exist, and nor does update_keypair.
            create_form=(
                Entry("name", "Name", required=True),
                Entry("public_key", "Public key", hint="ssh-ed25519 AAAA..."),
            ),
            create=lambda connection, **attrs: connection.compute.create_keypair(
                **attrs
            ),
            actions=(
                deletion(
                    lambda connection, name: connection.compute.delete_keypair(name),
                    "{name} will be deleted. Servers already built with it keep "
                    "the key they were given.",
                ),
            ),
        ),
        Resource(
            slug="security-groups",
            heading="Security groups",
            service="network",
            filters=(Filter("name", "Name"),),
            index=lambda connection, **q: connection.network.security_groups(**q),
            fetch=lambda connection, name: connection.network.get_security_group(
                name
            ),
            columns=(
                Column("ID", "id"),
                Column("Name", "name"),
                Column("Description", "description"),
                Column("Project", "project_id"),
                Column("Tags", joined("tags")),
                Column("Shared", "is_shared"),
            ),
            details=plainly(NEUTRON_NOISE),
            empty="No security groups in this project.",
            create_form=(
                Entry("name", "Name", required=True),
                Entry("description", "Description"),
            ),
            create=lambda connection, **attrs: (
                connection.network.create_security_group(**attrs)
            ),
            update_form=(
                Entry("name", "Name", required=True),
                Entry("description", "Description"),
            ),
            update=lambda connection, identifier, **attrs: (
                connection.network.update_security_group(identifier, **attrs)
            ),
            actions=(
                deletion(
                    lambda connection, name: (
                        connection.network.delete_security_group(name)
                    ),
                    "{name} will be deleted, and anything relying on its rules "
                    "will stop being allowed through.",
                ),
            ),
        ),
        Resource(
            slug="subnets",
            heading="Subnets",
            service="network",
            filters=(Filter("name", "Name"),),
            index=lambda connection, **q: connection.network.subnets(**q),
            fetch=lambda connection, name: connection.network.get_subnet(name),
            columns=(
                Column("ID", "id"),
                Column("Name", "name"),
                Column("Network", "network_id"),
                Column("Subnet", "cidr"),
            ),
            details=plainly(NEUTRON_NOISE),
            empty="No subnets in this project.",
            update_form=(
                Entry("name", "Name", required=True),
                Entry("description", "Description"),
            ),
            update=lambda connection, identifier, **attrs: (
                connection.network.update_subnet(identifier, **attrs)
            ),
            actions=(
                deletion(
                    lambda connection, name: connection.network.delete_subnet(name),
                    "{name} will be deleted, and the addresses it hands out "
                    "will stop being handed out.",
                ),
            ),
        ),
        Resource(
            slug="ports",
            heading="Ports",
            service="network",
            filters=(Filter("name", "Name"), Filter("status", "Status")),
            index=lambda connection, **q: connection.network.ports(**q),
            fetch=lambda connection, name: connection.network.get_port(name),
            columns=(
                Column("ID", "id"),
                Column("Name", "name"),
                Column("MAC Address", "mac_address"),
                Column("Fixed IP Addresses", joined("fixed_ips")),
                Column("Status", "status"),
            ),
            details=plainly(NEUTRON_NOISE),
            empty="No ports in this project.",
            update_form=(
                Entry("name", "Name", required=True),
                Entry("description", "Description"),
            ),
            update=lambda connection, identifier, **attrs: (
                connection.network.update_port(identifier, **attrs)
            ),
            actions=(
                deletion(
                    lambda connection, name: connection.network.delete_port(name),
                    "{name} will be deleted, and whatever is attached through "
                    "it will lose that attachment.",
                ),
            ),
        ),
        Resource(
            slug="floating-ips",
            heading="Floating IPs",
            service="network",
            # A floating IP has no name, so none of the usual filters.
            index=lambda connection, **q: connection.network.ips(**q),
            fetch=lambda connection, name: connection.network.get_ip(name),
            columns=(
                Column("ID", "id"),
                Column("Floating IP Address", "floating_ip_address"),
                Column("Fixed IP Address", "fixed_ip_address"),
                Column("Port", "port_id"),
                Column("Floating Network", "floating_network_id"),
                Column("Project", "project_id"),
            ),
            details=plainly(NEUTRON_NOISE),
            empty="No floating IPs in this project.",
            # `floating ip set` has a description and little else.
            update_form=(Entry("description", "Description"),),
            update=lambda connection, identifier, **attrs: (
                connection.network.update_ip(identifier, **attrs)
            ),
            actions=(
                deletion(
                    lambda connection, name: connection.network.delete_ip(name),
                    "{name} will be released back to the pool.",
                ),
            ),
        ),
    )
}
