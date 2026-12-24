"""Declarations of what the CLI prints for each kind of resource.

One declaration per kind, giving the columns of a listing, the fields of
a show page, how to fetch either, which service provides it, and what may
be created, updated or deleted. A page is its declaration, so it cannot
diverge from the command it is named after.

The machinery that renders these is in fields.py and is not specific to
OpenStack. This module is arranged by service.
"""

import typing

import openstack.exceptions
import os_service_types
from openstack.image.v2.image import Image

from . import errors
from .fields import Column, containers_in, fields_of, readable, rendered


# Attributes neutron resources carry that no page shows: a request
# header the SDK stores, and the former name for the project.
NEUTRON_NOISE = frozenset({"if_match", "tenant_id"})


def plainly(skips=frozenset(), ignore_none=False):
    """Build a show page for a kind whose fields need no special handling."""

    def details(connection, thing):
        shown = fields_of(thing, skips=skips, ignore_none=ignore_none)
        return rendered(shown, containers_in(shown))

    return details


def joined(attribute):
    """Build a column for a list or dict attribute, joined for display."""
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

# What `openstack server list` shows in the Image column for a server
# booted from a volume. Spelled as the CLI spells it, because it is
# searched for.
NO_IMAGE = "N/A (booted from volume)"

# The power state is a number in the API and a word in the CLI. The index
# is the number. The gaps are states nova does not report.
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
    """Return the Networks column as ``net=ip, ip; other=ip``."""
    return addresses_of(server.addresses)

def flavor_of(server):
    """Return the Flavor column.

    Compute embeds the flavor in the server from microversion 2.47, so
    this costs no request. Older clouds return only an id, which is shown
    as it is rather than resolved per server.
    """
    flavor = server.flavor
    if flavor is None:
        return ""
    return flavor.original_name or flavor.id or ""

def image_names(connection, servers):
    """Return a map of image id to name for the images these servers use.

    ``openstack server list`` shows image names, which compute does not
    return. Only the distinct images in the listing are requested: a cloud
    can hold far more images than a project holds servers.
    """
    found = {}
    for identifier in {s.image.id for s in servers if s.image and s.image.id}:
        # One image at a time, so a deleted or unreadable image costs
        # only its own name.
        name = errors.optionally(
            lambda i=identifier: connection.image.get_image(i).name,
            None,
            about="image names",
        )
        if name is not None:
            found[identifier] = name
    return found

def server_list(images, query=()):
    """Return the columns of ``openstack server list``."""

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
        # Only `server list --all-projects` adds this column. `volume
        # list --all-projects` does not.
        columns += (Column("Project ID", "project_id"),)
    return columns

# `openstack server show` prints the whole resource rather than a chosen few
# fields, so it is described by what to leave out rather than what to put in.

# Keys openstacksdk adds for convenience, which no API returns.
SERVER_SHOW_SKIPS = frozenset(
    {
        "block_device_mapping",
        # The create-time parameter. Compute reports the actual value in
        # has_config_drive.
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

# Keys shown only when the server has them.
SERVER_SHOW_OPTIONAL = frozenset({"admin_password", "fault", "security_groups"})

# Keys the CLI passes through a formatting column. The rest it prints as
# Python renders them, so an empty list shows as nothing in the tags row
# and as [] in the server_groups row.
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
    """Return the fields of ``openstack server show``."""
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

    # Attached volumes are the only field where the CLI discards empty
    # keys, along with the SDK's location.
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
# Compute: the server lifecycle
########################################################################

# `openstack server pause`, `suspend`, `lock`, `shelve`, `rescue` and
# their reverses, which are one call each and take nothing. Every
# optional argument the CLI has defaults to off and is not sent, as
# with --force and --hard elsewhere.
LIFECYCLE = (
    ("pause", "Pause", "pause_server", "Pausing {name}."),
    ("unpause", "Unpause", "unpause_server", "Unpausing {name}."),
    ("suspend", "Suspend", "suspend_server", "Suspending {name}."),
    ("resume", "Resume", "resume_server", "Resuming {name}."),
    ("lock", "Lock", "lock_server", "Locking {name}."),
    ("unlock", "Unlock", "unlock_server", "Unlocking {name}."),
    ("shelve", "Shelve", "shelve_server", "Shelving {name}."),
    ("unshelve", "Unshelve", "unshelve_server", "Unshelving {name}."),
    ("rescue", "Rescue", "rescue_server", "Rescuing {name}."),
    ("unrescue", "Unrescue", "unrescue_server", "Restoring {name} from rescue."),
)


def lifecycle_actions():
    """Build the verbs that take a server and nothing else."""

    def one(verb, label, call, done):
        return Action(
            verb,
            label,
            lambda connection, server, _call=call, **_: getattr(
                connection.compute, _call
            )(server),
            done,
        )

    return tuple(one(*described) for described in LIFECYCLE)


def being_resized(server):
    """Return whether nova is waiting to be told to keep a resize.

    A resize leaves the server in VERIFY_RESIZE until it is confirmed
    or reverted, and nothing else may be done to it meanwhile. The two
    verbs that end that state are offered only while it lasts.
    """
    return (server.status or "").upper() == "VERIFY_RESIZE"


def rebuild(connection, server, image_id=None, **_):
    """Recreate a server from an image.

    The image is optional, as it is for ``server rebuild``: left out,
    the server is rebuilt from the image it already runs. A server
    booted from a volume has no such image, and the CLI says so rather
    than guessing.
    """
    if not image_id:
        if not server.image or not server.image.id:
            raise Impossible(
                "An image is needed to rebuild a server booted from a volume."
            )
        image_id = server.image.id
    return connection.compute.rebuild_server(server, image_id)


########################################################################
# Compute: what a server is attached to
########################################################################

# `openstack server add floating ip`, `add volume` and `add security
# group`, and the three that undo them. Each joins a server to a
# resource of another kind, so each form offers the candidates rather
# than asking for an id to be typed.


class Impossible(Exception):
    """The request cannot be made, so the service is not asked.

    Carries wording for the reader. The CLI raises CommandError in the
    same places.
    """


def ports_of(connection, server):
    return list(connection.network.ports(device_id=server.id))


def free_floating_ips(connection):
    """Return the floating IPs that reach nothing yet."""
    return [
        (ip.id, ip.floating_ip_address)
        for ip in connection.network.ips()
        if not ip.port_id
    ]


def floating_ips_on(connection, server):
    """Return the floating IPs reaching this server."""
    reaching = {port.id for port in ports_of(connection, server)}
    return [
        (ip.id, ip.floating_ip_address)
        for ip in connection.network.ips()
        if ip.port_id in reaching
    ]


def free_volumes(connection):
    """Return the volumes that are not attached to anything."""
    return [
        (volume.id, volume.name or volume.id)
        for volume in connection.block_storage.volumes()
        if volume.status == "available"
    ]


def volumes_on(connection, server):
    """Return the volumes attached to this server."""
    return [
        (volume.id, volume.name or volume.id)
        for volume in connection.block_storage.volumes()
        if any(
            joined_at.get("server_id") == server.id
            for joined_at in volume.attachments or ()
        )
    ]


def groups_on(connection, server):
    """Return the server's security groups.

    Nova sends these with the server, so no further request is made.
    """
    return [(group["name"], group["name"]) for group in server.security_groups or ()]


def attach_floating_ip(connection, server, floating_ip_id=None, **_):
    """Associate a floating IP with one of the server's ports.

    A server may have several ports and only some of them reach an
    external network. Neutron answers 404 for a port with no gateway to
    the floating IP's network, so each is tried until one is accepted,
    as ``server add floating ip`` does.

    Where none is, neutron's own wording is reported. That 404 is not
    an absence: both the server and the address were chosen from this
    project, so naming the reason discovers nothing, and the reason is
    about the route between them. Left to the boundary it would become
    a blank "not found" page, where the CLI prints the explanation.
    """
    ports = ports_of(connection, server)
    if not ports:
        raise Impossible("That server has no port to attach a floating IP to.")
    refused = None
    for port in ports:
        try:
            return connection.network.update_ip(floating_ip_id, port_id=port.id)
        except openstack.exceptions.NotFoundException as missed:
            refused = missed
    raise Impossible(errors.reason(refused))


def detach_floating_ip(connection, server, floating_ip_id=None, **_):
    """Release a floating IP from the port it reaches."""
    return connection.network.update_ip(floating_ip_id, port_id=None)


def attach_volume(connection, server, volume_id=None, device=None, **_):
    """Attach a volume, letting nova choose the device unless one is given."""
    return connection.compute.create_volume_attachment(
        server, volumeId=volume_id, device=device or None
    )


def detach_volume(connection, server, volume_id=None, **_):
    """Detach a volume, reporting rather than ignoring an absent one."""
    return connection.compute.delete_volume_attachment(
        server, volume_id, ignore_missing=False
    )


def attach_security_group(connection, server, group=None, **_):
    """Add a security group, named by whichever the picker could offer.

    The string is passed through rather than wrapped in a name, as the
    CLI wraps it. Nova's field is called name and accepts an id as
    well, and the SDK fills it from the id where it has no name, so
    either reaches nova intact. Adding offers ids, because the groups
    are listed and neutron allows two of them the same name. Removing
    offers names, because nova sends the server's groups with no ids.
    """
    return connection.compute.add_security_group_to_server(server, group)


def detach_security_group(connection, server, group=None, **_):
    return connection.compute.remove_security_group_from_server(server, group)

########################################################################
# Compute: flavors
########################################################################

def flavor_access(connection, flavor):
    """Return the projects allowed a private flavor, or None if public.

    Not an attribute of the flavor. Nova serves it separately, and the
    CLI requests it only for a private flavor.
    """
    if flavor.is_public:
        return None  # what the CLI reports for a public flavor
    granted = errors.optionally(
        lambda: list(connection.compute.get_flavor_access(flavor.id)),
        None,
        about="which projects may use this flavor",
    )
    if granted is None:
        # An unanswered request is not the same as no projects, and None
        # would be read as the line above.
        return ""
    return [
        access.get("tenant_id") if isinstance(access, dict) else access.tenant_id
        for access in granted
    ]

def flavor_details(connection, flavor):
    """Return the fields of ``openstack flavor show``."""
    # original_name is the SDK's copy of name, kept for servers that embed
    # a flavor. The CLI hides it.
    shown = fields_of(flavor, skips={"original_name"})
    shown["access_project_ids"] = flavor_access(connection, flavor)
    return rendered(shown, containers_in(shown))

########################################################################
# Image
########################################################################

# The glance resource class declares every property an image may carry,
# and a real image sets about a quarter of them. The unset are omitted.
image_details = plainly(ignore_none=True)

########################################################################
# Network
########################################################################

network_details = plainly(NEUTRON_NOISE)

# A rule carries no name and no tags, so the CLI hides both along with
# the usual neutron noise.
RULE_SHOW_SKIPS = NEUTRON_NOISE | {"name", "tags"}

rule_details = plainly(RULE_SHOW_SKIPS)

# Protocols neutron counts as ICMP, by name and by number. The port
# range fields carry the ICMP type and code for these, so they are
# displayed differently.
ICMP_PROTOCOLS = frozenset({"icmp", "icmpv6", "ipv6-icmp", "1", "58"})

# Protocols that imply an IPv6 rule, by number. Any name beginning
# ipv6- implies one as well.
IPV6_PROTOCOL_NUMBERS = frozenset({"41", "43", "44", "58", "59", "60"})


def is_icmp(protocol):
    return protocol in ICMP_PROTOCOLS


def is_ipv6(protocol):
    if protocol is None:
        return False
    return protocol.startswith("ipv6-") or protocol in IPV6_PROTOCOL_NUMBERS


def port_range(rule):
    """Return the Port Range column of ``security group rule list``.

    An ICMP rule reuses the two port fields for the type and the code,
    and reads ``type=3:code=0``. Any other rule reads ``22:24``, with a
    single port repeated on both sides. A rule covering everything
    leaves the fields unset and the column blank.
    """
    low, high = rule.port_range_min, rule.port_range_max
    if is_icmp(rule.protocol):
        shown = ""
        if low:
            shown += f"type={low}"
        if high:
            shown += f":code={high}"
        return shown
    if not low and not high:
        return ""
    return f"{low if low is not None else high}:{high if high is not None else low}"


def ip_range(rule):
    """Return the IP Range column, filling in the prefix neutron omits.

    Neutron leaves remote_ip_prefix unset for a rule that allows every
    address. The CLI prints the prefix that means the same thing.
    """
    if rule.remote_ip_prefix is not None:
        return rule.remote_ip_prefix
    return {"IPv4": "0.0.0.0/0", "IPv6": "::/0"}.get(rule.ether_type, "")


def rule_list(extras, query=()):
    """Return the columns of ``openstack security group rule list``."""
    columns = (
        Column("ID", "id"),
        Column("IP Protocol", "protocol"),
        Column("Ethertype", "ether_type"),
        Column("IP Range", ip_range),
        Column("Port Range", port_range),
        Column("Direction", "direction"),
        Column("Remote Security Group", "remote_group_id"),
        Column("Remote Address Group", "remote_address_group_id"),
    )
    if not dict(query).get("security_group_id"):
        # The CLI adds this column only when the listing covers more
        # than one group, which is when no group was named.
        columns += (Column("Security Group", "security_group_id"),)
    return columns


def security_group_rule(connection, **attrs):
    """Create a rule, applying the defaults the CLI applies.

    Neutron accepts a rule with almost nothing set and leaves the rest
    unset, which is not what the CLI produces from the same input. Three
    defaults are filled in here so that a rule created from this form
    matches the one ``security group rule create`` would have made:
    ingress, an ethertype following the protocol, and the prefix that
    allows every address.

    A protocol of ``any`` means every protocol, which neutron spells as
    no protocol at all.
    """
    protocol = attrs.get("protocol")
    if protocol == "any":
        protocol = None
    attrs["protocol"] = protocol
    attrs.setdefault("direction", "ingress")
    if not attrs.get("ether_type"):
        attrs["ether_type"] = "IPv6" if is_ipv6(protocol) else "IPv4"
    pointed_elsewhere = attrs.get("remote_group_id") or attrs.get("remote_ip_prefix")
    if not pointed_elsewhere:
        attrs["remote_ip_prefix"] = (
            "::/0" if attrs["ether_type"] == "IPv6" else "0.0.0.0/0"
        )
    return connection.network.create_security_group_rule(**attrs)


def groups_to_choose(connection):
    """Return this project's security groups as picker options.

    Narrowed to the project, unlike the listing. Neutron shows an
    administrator every project's groups, and most clouds call one of
    them default, so an unnarrowed picker offers several entries
    reading "default" of which only one can be chosen. Nova resolves a
    group within the server's project and a rule belongs to a group in
    its own, so the rest are not candidates at all.
    """
    return [
        (group.id, group.name)
        for group in connection.network.security_groups(
            project_id=connection.current_project_id
        )
    ]


def directions(connection):
    """Return the directions a rule may apply to. The CLI defaults to
    ingress."""
    return [("ingress", "ingress"), ("egress", "egress")]


def ethertypes(connection):
    """Return the ethertypes a rule may carry."""
    return [("IPv4", "IPv4"), ("IPv6", "IPv6")]

########################################################################
# Block storage: volumes
########################################################################

def server_names(connection, volumes):
    """Return a map of server id to name for the attached servers.

    ``volume list`` shows a server's name where it has one and its id
    otherwise, listing the project's servers once. Skipped when nothing is
    attached.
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
    """Return the Attached to column, spaced as the CLI spaces it."""
    return "".join(
        "Attached to {} on {} ".format(
            names.get(attachment["server_id"], attachment["server_id"]),
            attachment["device"],
        )
        for attachment in volume.attachments or ()
    )

def volume_list(names, query=()):
    """Return the columns of ``openstack volume list``."""
    return (
        Column("ID", "id"),
        Column("Name", "name"),
        Column("Status", "status"),
        Column("Size", "size"),
        Column("Attached to", lambda volume: attached_to(volume, names)),
    )

# Columns cinder no longer populates, and create-only parameters. The CLI
# drops the same set, under the API's names.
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
    """Return the fields of ``openstack volume show``."""
    shown = fields_of(volume, skips=VOLUME_SHOW_SKIPS, optional=VOLUME_SHOW_OPTIONAL)
    return rendered(shown, containers_in(shown))

########################################################################
# The registry
########################################################################

# Clouds name the same service differently by age, so volumev3 and
# block-storage must normalise to one name before a lookup. openstacksdk
# provides the table.
SERVICE_TYPES = os_service_types.ServiceTypes()

def catalogue_of(connection):
    """Return the service types in this token's catalogue, or None.

    Read from the token rather than requested, so it costs nothing.
    Reports whether a service is on this cloud, not whether it responds:
    a listed but silent service still returns its own 503.
    """
    catalogue = connection.session.auth.get_access(connection.session).service_catalog
    offered = {
        SERVICE_TYPES.get_service_type(entry["type"]) or entry["type"]
        for entry in catalogue.catalog
    }
    # An empty catalogue means the token carried none, not that the cloud
    # runs no services.
    return offered or None

class Action(typing.NamedTuple):
    """An operation the CLI can perform on one resource."""

    name: str  # the URL segment, and the CLI's verb
    label: str  # the button text
    perform: typing.Any  # connection, identifier -> None
    done: str  # message on success, formatted with {name}
    # Values to collect before the action runs, as a create form does.
    form: tuple = ()
    # Set on an operation that cannot be undone, to the question to ask.
    # The CLI does not confirm, but a button is easier to press by
    # accident than a command is to type.
    confirm: str = ""
    # The heading of that question, formatted with {name}. The default
    # reads for a verb taking the resource itself, as "Delete plum?"
    # does. A verb taking something else needs its own: "Remove volume
    # plum?" reads as though the volume were called plum.
    heading: str = ""
    # Whether the resource no longer exists afterwards.
    vanishes: bool = False
    # Where the verb completes a transaction rather than standing on
    # its own, the states it applies in: item -> whether to offer it.
    # Every other verb is offered always, as the CLI offers it, and
    # refused by the service where the state is wrong.
    when: typing.Any = None


class Entry(typing.NamedTuple):
    """One field of a create or update form.

    The name is both the form field and the keyword sent to the SDK.
    Every create and update in openstacksdk takes ``**attrs``.
    """

    name: str
    label: str
    kind: str = "text"  # text, number, or choose
    required: bool = False
    hint: str = ""
    # Smallest accepted value for a number. A flavor disk of 0 is legal
    # and means the image's own size.
    minimum: int = 1
    # For a choose: connection -> [(value, label)].
    options: typing.Any = None
    # For a choose on an action form, where what may be chosen depends
    # on the resource being acted upon: connection, item -> them. An
    # action that detaches something offers only what is attached.
    options_of: typing.Any = None
    # Converts the chosen value into what the service expects.
    shape: typing.Any = None


class Filter(typing.NamedTuple):
    """One way a listing may be narrowed, as the CLI narrows it."""

    name: str  # the key in the query string and in the SDK call
    label: str


class Resource(typing.NamedTuple):
    """One kind of resource, and the pages that show it."""

    slug: str  # the URL segment, and the CLI's plural
    heading: str
    index: typing.Any  # connection -> the items
    fetch: typing.Any  # connection, id -> one item
    columns: typing.Any  # the list columns, or extras -> them
    details: typing.Any  # connection, item -> (label, value) pairs
    empty: str
    # What the CLI allows this listing to be narrowed by. Only these
    # reach the SDK; an undeclared query parameter is dropped.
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
    # A further call the listing can do without, usually resolving names
    # for ids. Its result is passed to `columns`. It may fail, in which
    # case the listing shows ids.
    enrich: typing.Any = None
    # The service this requires, spelled as the catalogue spells it.
    service: str = "cloud"
    # Shown when the cloud has no such service. The generated line is
    # usually sufficient.
    absent: str = ""
    # Set where the CLI sorts a listing rather than printing it in the
    # order received. Most do not. `image list` defaults to
    # --sort name:asc.
    sort: typing.Any = None

    @property
    def label(self):
        """Return the service name in a form fit for display."""
        return self.service.replace("-", " ")

    @property
    def excuse(self):
        return self.absent or f"no {self.label} service on this cloud"

    def offered_by(self, catalogue):
        """Return whether this cloud lists the service.

        A catalogue of None means the question could not be answered, and
        everything is offered.
        """
        return catalogue is None or self.service in catalogue

    def extras(self, connection, items):
        """Return the enrichment for this listing, or nothing.

        Wrapped here, so a resource declaring an enrichment need not also
        handle its failure. Only the primary call may fail the page.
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

    def offered_for(self, item):
        """Return the verbs worth showing beside this one resource.

        Only a verb completing a transaction is withheld. The rest are
        offered whatever the state, as the CLI offers them, and the
        service explains any it will not do.
        """
        return tuple(
            doing for doing in self.actions if doing.when is None or doing.when(item)
        )

    def query_from(self, given):
        """Return the declared filters present in the request.

        Undeclared parameters are ignored, so a URL cannot pass arbitrary
        keywords to the SDK.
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
    """Return public flavors as picker options, as the CLI requests them."""
    return [(f.id, f.name) for f in connection.compute.flavors(is_public=True)]


def images_to_choose(connection):
    """Return images as picker options, in the order the CLI prints."""
    return sorted(
        ((i.id, i.name) for i in connection.image.images()),
        key=lambda pair: str(pair[1]),
    )


def disk_formats(connection):
    """Return the disk formats glance accepts."""
    return [
        (f, f)
        for f in (
            "raw", "qcow2", "vhd", "vhdx", "vmdk", "vdi",
            "iso", "ploop", "ami", "ari", "aki",
        )
    ]


def container_formats(connection):
    """Return the container formats glance accepts."""
    return [(f, f) for f in ("bare", "ovf", "ova", "docker", "ami", "ari", "aki")]


def ip_versions(connection):
    """Return the IP versions a subnet may use. The CLI defaults to 4."""
    return [("4", "4"), ("6", "6")]


def networks_to_choose(connection):
    return [(n.id, n.name) for n in connection.network.networks()]


def queued_image(connection, **attrs):
    """Create an image record holding no data.

    Not ``connection.image.create_image``. That is the cloud layer, which
    with no file given tests the submitted name against the filesystem
    and uploads the file if one is there, so a name of ``/etc/passwd``
    reads that file. It also looks the name up first, which raises
    DuplicateResource when two images already share it, a thing glance
    permits.

    ``_create`` is what every other ``create_<kind>`` in the SDK calls,
    and it creates the record and nothing else.
    """
    return connection.image._create(Image, **attrs)


def deletion(remove, caution):
    """Build the delete action, which every kind has.

    Every service takes the plain call. The CLI's --force, --cascade and
    the rest default to off and are not sent.
    """
    return Action(
        "delete",
        "Delete",
        # Actions are called with the collected values, of which a
        # delete has none.
        lambda connection, name, **_: remove(connection, name),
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
                    lambda connection, name, **_: connection.compute.start_server(
                        name
                    ),
                    "Starting {name}.",
                ),
                Action(
                    "stop",
                    "Stop",
                    lambda connection, name, **_: connection.compute.stop_server(
                        name
                    ),
                    "Stopping {name}.",
                ),
                Action(
                    # SOFT, which is what `server reboot` sends unless it
                    # is told --hard.
                    "reboot",
                    "Reboot",
                    lambda connection, name, **_: connection.compute.reboot_server(
                        name, "SOFT"
                    ),
                    "Rebooting {name}.",
                ),
                Action(
                    "add-floating-ip",
                    "Add floating IP",
                    attach_floating_ip,
                    "Gave {name} a floating IP.",
                    form=(
                        Entry(
                            "floating_ip_id",
                            "Floating IP",
                            kind="choose",
                            required=True,
                            options=free_floating_ips,
                            hint="one that reaches nothing yet",
                        ),
                    ),
                ),
                Action(
                    "remove-floating-ip",
                    "Remove floating IP",
                    detach_floating_ip,
                    "Took a floating IP away from {name}.",
                    form=(
                        Entry(
                            "floating_ip_id",
                            "Floating IP",
                            kind="choose",
                            required=True,
                            options_of=floating_ips_on,
                            hint="one reaching this server",
                        ),
                    ),
                ),
                Action(
                    "add-volume",
                    "Add volume",
                    attach_volume,
                    "Attached a volume to {name}.",
                    form=(
                        Entry(
                            "volume_id",
                            "Volume",
                            kind="choose",
                            required=True,
                            options=free_volumes,
                            hint="one that is available",
                        ),
                        Entry("device", "Device", hint="/dev/vdb"),
                    ),
                ),
                Action(
                    "remove-volume",
                    "Remove volume",
                    detach_volume,
                    "Detached a volume from {name}.",
                    form=(
                        Entry(
                            "volume_id",
                            "Volume",
                            kind="choose",
                            required=True,
                            options_of=volumes_on,
                            hint="one attached to this server",
                        ),
                    ),
                    heading="Remove a volume from {name}?",
                    confirm="A volume detached from {name} while it is "
                            "running may leave the filesystem on it damaged.",
                ),
                Action(
                    "add-security-group",
                    "Add security group",
                    attach_security_group,
                    "Added a security group to {name}.",
                    form=(
                        Entry(
                            "group",
                            "Security group",
                            kind="choose",
                            required=True,
                            options=groups_to_choose,
                        ),
                    ),
                ),
                Action(
                    "remove-security-group",
                    "Remove security group",
                    detach_security_group,
                    "Removed a security group from {name}.",
                    form=(
                        Entry(
                            "group",
                            "Security group",
                            kind="choose",
                            required=True,
                            options_of=groups_on,
                            hint="one this server carries",
                        ),
                    ),
                    heading="Remove a security group from {name}?",
                    confirm="Traffic {name} allows only through that group "
                            "will stop being allowed.",
                ),
            )
            + lifecycle_actions()
            + (
                Action(
                    "resize",
                    "Resize",
                    lambda connection, server, flavor_id=None, **_: (
                        connection.compute.resize_server(server, flavor_id)
                    ),
                    "Resizing {name}.",
                    form=(
                        Entry(
                            "flavor_id",
                            "Flavor",
                            kind="choose",
                            required=True,
                            options=flavors_to_choose,
                        ),
                    ),
                ),
                Action(
                    "resize-confirm",
                    "Confirm resize",
                    lambda connection, server, **_: (
                        connection.compute.confirm_server_resize(server)
                    ),
                    "Kept the new size of {name}.",
                    when=being_resized,
                ),
                Action(
                    "resize-revert",
                    "Revert resize",
                    lambda connection, server, **_: (
                        connection.compute.revert_server_resize(server)
                    ),
                    "Put {name} back to its old size.",
                    when=being_resized,
                ),
                Action(
                    "rebuild",
                    "Rebuild",
                    rebuild,
                    "Rebuilding {name}.",
                    form=(
                        Entry(
                            "image_id",
                            "Image",
                            kind="choose",
                            options=images_to_choose,
                            hint="the one it already runs, unless set",
                        ),
                    ),
                    heading="Rebuild {name}?",
                    confirm="{name} is recreated from the image. Anything "
                            "written to a disk that is not a volume is lost.",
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
            # `openstack image create` without --file makes a queued image
            # holding no data. `image import` then fetches the data.
            create_form=(
                Entry("name", "Name", required=True),
                Entry("disk_format", "Disk format", kind="choose",
                      required=True, options=disk_formats),
                Entry("container_format", "Container format", kind="choose",
                      required=True, options=container_formats),
            ),
            create=lambda connection, **attrs: queued_image(connection, **attrs),
            update_form=(Entry("name", "Name", required=True),),
            update=lambda connection, identifier, **attrs: connection.image.update_image(identifier, **attrs),
            actions=(
                Action(
                    # `openstack image import --method web-download --uri`.
                    # Glance fetches the data itself, so no upload passes
                    # through this application.
                    "import",
                    "Import from URL",
                    lambda connection, name, **attrs: connection.image.import_image(
                        name, method="web-download", uri=attrs["uri"]
                    ),
                    "Importing {name}.",
                    form=(
                        Entry("uri", "URL", required=True,
                              hint="https://example.com/cirros.img"),
                    ),
                ),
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
            create_form=(
                Entry("name", "Name", required=True),
                Entry("ram", "RAM in MB", kind="number", required=True,
                      hint="256"),
                # The CLI defaults this to 0, which means the image's size.
                Entry("disk", "Disk in GB", kind="number", required=True,
                      minimum=0, hint="0"),
                Entry("vcpus", "VCPUs", kind="number", required=True, hint="1"),
            ),
            create=lambda connection, **attrs: connection.compute.create_flavor(
                **attrs
            ),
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
            slug="security-group-rules",
            heading="Security group rules",
            service="network",
            # What the CLI narrows this listing by. It parses
            # --ethertype as well but never sends it, so that one is
            # left out rather than copied as a filter that does nothing.
            filters=(
                Filter("security_group_id", "Security group"),
                Filter("protocol", "IP protocol"),
                Filter("direction", "Direction"),
            ),
            index=lambda connection, **q: (
                connection.network.security_group_rules(**q)
            ),
            fetch=lambda connection, name: (
                connection.network.get_security_group_rule(name)
            ),
            columns=rule_list,
            details=rule_details,
            empty="No security group rules in this project.",
            create_form=(
                Entry(
                    "security_group_id",
                    "Security group",
                    kind="choose",
                    required=True,
                    options=groups_to_choose,
                ),
                Entry(
                    "direction",
                    "Direction",
                    kind="choose",
                    options=directions,
                    hint="ingress unless set",
                ),
                Entry(
                    "ether_type",
                    "Ethertype",
                    kind="choose",
                    options=ethertypes,
                    hint="follows the protocol unless set",
                ),
                Entry("protocol", "IP protocol", hint="tcp, udp, icmp, 0-255 or any"),
                Entry(
                    "port_range_min",
                    "Port range start",
                    kind="number",
                    minimum=0,
                    hint="or the ICMP type",
                ),
                Entry(
                    "port_range_max",
                    "Port range end",
                    kind="number",
                    minimum=0,
                    hint="or the ICMP code",
                ),
                Entry(
                    "remote_ip_prefix",
                    "Remote IP address block",
                    hint="0.0.0.0/0",
                ),
                Entry(
                    "remote_group_id",
                    "Remote security group",
                    kind="choose",
                    options=groups_to_choose,
                    hint="in place of an address block",
                ),
                Entry("description", "Description"),
            ),
            create=security_group_rule,
            # `openstack security group rule` has no set command. A rule
            # is replaced rather than changed.
            actions=(
                deletion(
                    lambda connection, name: (
                        connection.network.delete_security_group_rule(name)
                    ),
                    "{name} will be deleted, and the traffic it allows will "
                    "stop being allowed through.",
                ),
            ),
        ),
        Resource(
            slug="subnets",
            create_form=(
                Entry("name", "Name", required=True),
                Entry(
                    "network_id",
                    "Network",
                    kind="choose",
                    required=True,
                    options=networks_to_choose,
                ),
                Entry(
                    "cidr",
                    "Subnet range",
                    required=True,
                    hint="192.168.0.0/24",
                ),
                Entry(
                    "ip_version",
                    "IP version",
                    kind="choose",
                    required=True,
                    options=ip_versions,
                    shape=int,
                ),
            ),
            create=lambda connection, **attrs: connection.network.create_subnet(
                **attrs
            ),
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
            create_form=(
                Entry("name", "Name", required=True),
                Entry(
                    "network_id",
                    "Network",
                    kind="choose",
                    required=True,
                    options=networks_to_choose,
                ),
                Entry("description", "Description"),
            ),
            create=lambda connection, **attrs: connection.network.create_port(
                **attrs
            ),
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
            # A floating IP has no name. The CLI takes the network it
            # comes from as its only required argument.
            create_form=(
                Entry(
                    "floating_network_id",
                    "Network",
                    kind="choose",
                    required=True,
                    options=networks_to_choose,
                ),
                Entry("description", "Description"),
            ),
            create=lambda connection, **attrs: connection.network.create_ip(
                **attrs
            ),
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
