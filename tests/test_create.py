"""Creating something, and being told when the form is not enough."""

import operator
import re
import types
import unittest.mock as mock

import keystoneauth1.exceptions
import openstack.exceptions
import pytest

from stratus import auth, resources

PROJECT = "54766a28ae56492591852dc1b53e9b66"
LOGGED_IN = {
    "auth_url": "https://keystone.test/v3",
    "username": "admin",
    "user_domain_name": "Default",
    "token": "a-token",
}
CREATABLE = sorted(k for k, r in resources.CATALOGUE.items() if r.creatable)
NOT_CREATABLE = sorted(
    k for k, r in resources.CATALOGUE.items() if not r.creatable
)


def create_call(kind):
    """Which proxy call this kind's create makes, per its declaration."""
    probe = mock.MagicMock()
    resources.CATALOGUE[kind].create(probe, name="x")
    return probe.mock_calls[0][0]


# What each picker offers in these tests, and so what may be chosen.
CHOICES = {
    "flavor_id": ("flavor-1", "m1.nano"),
    "image_id": ("image-1", "cirros"),
    "networks": ("network-1", "shared"),
    "network_id": ("network-1", "shared"),
    "floating_network_id": ("network-1", "shared"),
    "ip_version": ("4", "4"),
    "disk_format": ("raw", "raw"),
    "container_format": ("bare", "bare"),
    "security_group_id": ("group-1", "default"),
    "remote_group_id": ("group-1", "default"),
    "direction": ("ingress", "ingress"),
    "ether_type": ("IPv4", "IPv4"),
}

# Kinds whose create fills in a value the form left blank, because the
# CLI fills in the same one. Everything else sends only what was typed.
DEFAULTED = {
    "security-group-rules": {
        "direction",
        "ether_type",
        "protocol",
        "remote_ip_prefix",
    },
}


def enough_for(kind):
    """A form filled in just enough to be accepted."""
    filled = {}
    for entry in resources.CATALOGUE[kind].create_form:
        if not entry.required:
            continue
        if entry.kind == "choose":
            filled[entry.name] = CHOICES[entry.name][0]
        elif entry.kind == "number":
            filled[entry.name] = "4"
        else:
            filled[entry.name] = "a-thing"
    return filled


@pytest.fixture
def cloud(client):
    with client.session_transaction() as session:
        session[auth.CLOUD] = LOGGED_IN
    connection = mock.MagicMock()
    connection.session.get_user_id.return_value = "a-user"
    connection.session.auth.get_access.return_value.project_name = "admin"
    # What the pickers find when they ask the cloud. Namespaces rather
    # than mocks: MagicMock(name=...) names the mock, it does not give it
    # an attribute called name.
    def offering(field):
        value, label = CHOICES[field]
        # subnet_ids because the networks listing draws from the same
        # call and reads it directly rather than through a column.
        return [types.SimpleNamespace(id=value, name=label, subnet_ids=[])]

    connection.compute.flavors.return_value = offering("flavor_id")
    connection.image.images.return_value = offering("image_id")
    # Three picker fields draw on the same call.
    connection.network.networks.return_value = offering("networks")
    # Two more do: a rule names the group it belongs to and may name
    # another as its remote end.
    connection.network.security_groups.return_value = offering("security_group_id")

    made = mock.MagicMock()
    made.id, made.name = "new-id", "a-thing"
    for kind in CREATABLE:
        operator.attrgetter(create_call(kind))(connection).return_value = made
    with mock.patch("stratus.auth.connection", return_value=connection):
        yield connection


def form_at(kind):
    return f"/projects/{PROJECT}/{kind}/create"


def sent(cloud, kind):
    return operator.attrgetter(create_call(kind))(cloud).call_args.kwargs


class TestWhichKindsOfferIt:
    @pytest.mark.parametrize("kind", CREATABLE)
    def test_the_listing_links_to_the_form(self, client, cloud, kind):
        page = client.get(f"/projects/{PROJECT}/{kind}").get_data(as_text=True)
        assert f'href="{form_at(kind)}"' in page

    def test_a_kind_that_cannot_be_made_offers_nothing(self, client, cloud):
        """Checked against a kind made for it, so the registry may change."""
        plain = resources.CATALOGUE["images"]._replace(
            slug="uncreatable", create_form=(), create=None
        )
        with mock.patch.dict(
            resources.CATALOGUE, {"uncreatable": plain}
        ):
            assert not plain.creatable
            page = client.get(f"/projects/{PROJECT}/uncreatable").get_data(
                as_text=True
            )
            assert f'href="{form_at("uncreatable")}"' not in page
            assert client.get(form_at("uncreatable")).status_code == 404
            assert client.post(
                form_at("uncreatable"), data={"name": "x"}
            ).status_code == 404

    def test_every_kind_here_can_be_created(self):
        """True today. The test above does not depend on it."""
        assert not NOT_CREATABLE

    def test_new_does_not_shadow_a_thing(self, client, cloud):
        """The static segment wins, so ids still reach the show page."""
        assert client.get(f"/projects/{PROJECT}/volumes/some-id").status_code == 200


@pytest.mark.parametrize("kind", CREATABLE)
class TestTheForm:
    def test_it_asks_for_what_the_cli_asks_for(self, client, cloud, kind):
        page = client.get(form_at(kind)).get_data(as_text=True)
        for entry in resources.CATALOGUE[kind].create_form:
            assert f'name="{entry.name}"' in page

    def test_it_needs_a_token(self, client, cloud, kind):
        response = client.post(form_at(kind), data=enough_for(kind), csrf_token=False)
        assert response.status_code == 400
        operator.attrgetter(create_call(kind))(cloud).assert_not_called()

    def test_filling_it_in_makes_the_thing(self, client, cloud, kind):
        client.post(form_at(kind), data=enough_for(kind))
        operator.attrgetter(create_call(kind))(cloud).assert_called_once()

    def test_afterwards_you_land_on_what_you_made(self, client, cloud, kind):
        response = client.post(form_at(kind), data=enough_for(kind))
        assert response.headers["Location"] == (
            f"/projects/{PROJECT}/{kind}/new-id"
        )

    def test_a_blank_required_field_never_reaches_the_cloud(
        self, client, cloud, kind
    ):
        """Asking a service to tell you what the form already knows."""
        response = client.post(form_at(kind), data={})
        assert response.status_code == 200
        assert "is needed" in response.get_data(as_text=True)
        operator.attrgetter(create_call(kind))(cloud).assert_not_called()

    def test_what_was_typed_survives_a_complaint(self, client, cloud, kind):
        filled = dict(enough_for(kind))
        first = sorted(filled)[0]
        filled[first] = ""
        page = client.post(form_at(kind), data=filled).get_data(as_text=True)
        for name, value in filled.items():
            if value:
                assert f'value="{value}"' in page

    def test_an_empty_optional_field_is_not_sent(self, client, cloud, kind):
        client.post(form_at(kind), data=enough_for(kind))
        defaulted = DEFAULTED.get(kind, frozenset())
        for entry in resources.CATALOGUE[kind].create_form:
            if not entry.required and entry.name not in defaulted:
                assert entry.name not in sent(cloud, kind)

    def test_a_refusal_comes_back_to_the_form(self, client, cloud, kind):
        operator.attrgetter(create_call(kind))(cloud).side_effect = (
            openstack.exceptions.BadRequestException("no good", http_status=400)
        )
        response = client.post(form_at(kind), data=enough_for(kind))
        assert response.status_code == 200
        assert "no good" in response.get_data(as_text=True)

    def test_an_outage_is_still_an_outage(self, client, cloud, kind):
        operator.attrgetter(create_call(kind))(cloud).side_effect = (
            keystoneauth1.exceptions.ConnectFailure("refused")
        )
        assert client.post(form_at(kind), data=enough_for(kind)).status_code == 503


class TestNumbers:
    """Volumes want a size, and a size is not any old string."""

    def size_form(self, **over):
        filled = {"name": "a-thing", "size": "4"}
        filled.update(over)
        return filled

    def test_a_number_arrives_as_a_number(self, client, cloud):
        client.post(form_at("volumes"), data=self.size_form())
        assert sent(cloud, "volumes")["size"] == 4

    @pytest.mark.parametrize("bad", ["none", "4.5", "-1", "0"])
    def test_anything_else_is_sent_back(self, client, cloud, bad):
        response = client.post(form_at("volumes"), data=self.size_form(size=bad))
        assert response.status_code == 200
        assert "whole number" in response.get_data(as_text=True)
        cloud.block_storage.create_volume.assert_not_called()

    def test_a_blank_size_is_blank_rather_than_bad(self, client, cloud):
        """Nothing typed is a different complaint from nonsense typed."""
        response = client.post(form_at("volumes"), data=self.size_form(size="  "))
        assert "is needed" in response.get_data(as_text=True)
        cloud.block_storage.create_volume.assert_not_called()

    def test_a_bad_number_does_not_lose_the_name(self, client, cloud):
        page = client.post(
            form_at("volumes"), data=self.size_form(name="keepme", size="nonsense")
        ).get_data(as_text=True)
        assert 'value="keepme"' in page
        assert 'value="nonsense"' in page


def test_the_new_thing_is_named_in_the_message(client, cloud):
    page = client.post(
        form_at("networks"), data=enough_for("networks"), follow_redirects=True
    ).get_data(as_text=True)
    said = re.search(r'<p class="flash done">(.*?)</p>', page, re.S)
    assert said and "a-thing" in said.group(1)


class TestPickers:
    """A form beats a command line by not making you know ids by heart."""

    def test_the_choices_come_from_the_cloud(self, client, cloud):
        page = client.get(form_at("servers")).get_data(as_text=True)
        pickers = [e for e in resources.CATALOGUE["servers"].create_form
                   if e.kind == "choose"]
        assert pickers
        for entry in pickers:
            value, label = CHOICES[entry.name]
            assert f'value="{value}"' in page
            assert f">{label}</option>" in page

    def test_a_flavor_is_asked_for_the_way_the_cli_asks(self, client, cloud):
        client.get(form_at("servers"))
        cloud.compute.flavors.assert_called_with(is_public=True)

    def test_a_value_nobody_offered_is_refused(self, client, cloud):
        """A select is a suggestion; the form comes back saying anything."""
        filled = dict(enough_for("servers"), flavor_id="one-i-invented")
        response = client.post(form_at("servers"), data=filled)
        assert response.status_code == 200
        assert "not one of the choices" in response.get_data(as_text=True)
        cloud.compute.create_server.assert_not_called()

    def test_what_was_chosen_comes_back_chosen(self, client, cloud):
        filled = dict(enough_for("servers"), name="")
        page = client.post(form_at("servers"), data=filled).get_data(as_text=True)
        assert f'value="{CHOICES["flavor_id"][0]}"\n            selected' in page or (
            f'value="{CHOICES["flavor_id"][0]}"' in page and "selected" in page
        )

    def test_a_network_is_shaped_the_way_nova_wants_it(self, client, cloud):
        """Nova takes a list of attachments, not a bare id."""
        filled = dict(enough_for("servers"), networks=CHOICES["networks"][0])
        client.post(form_at("servers"), data=filled)
        assert sent(cloud, "servers")["networks"] == [
            {"uuid": CHOICES["networks"][0]}
        ]

    def test_the_other_fields_go_as_they_are(self, client, cloud):
        client.post(form_at("servers"), data=enough_for("servers"))
        attrs = sent(cloud, "servers")
        assert attrs["flavor_id"] == CHOICES["flavor_id"][0]
        assert attrs["image_id"] == CHOICES["image_id"][0]
        assert attrs["name"] == "a-thing"

    def test_a_dead_service_leaves_an_empty_picker_not_a_dead_page(
        self, client, cloud
    ):
        cloud.image.images.side_effect = keystoneauth1.exceptions.ConnectFailure(
            "refused"
        )
        response = client.get(form_at("servers"))
        assert response.status_code == 200
        page = response.get_data(as_text=True)
        assert "Shown without the image list" in page
        assert f'value="{CHOICES["flavor_id"][0]}"' in page  # the rest still work


class TestNeutronCreates:
    """Subnets, ports and floating IPs, which need a network chosen."""

    def test_a_subnet_sends_the_version_as_a_number(self, client, cloud):
        """The form returns strings; neutron wants an integer."""
        client.post(form_at("subnets"), data=enough_for("subnets"))
        assert cloud.network.create_subnet.call_args.kwargs["ip_version"] == 4

    def test_the_version_picker_offers_both(self, client, cloud):
        page = client.get(form_at("subnets")).get_data(as_text=True)
        assert '<option value="4"' in page
        assert '<option value="6"' in page

    def test_a_version_nobody_offered_is_refused(self, client, cloud):
        filled = dict(enough_for("subnets"), ip_version="5")
        response = client.post(form_at("subnets"), data=filled)
        assert "not one of the choices" in response.get_data(as_text=True)
        cloud.network.create_subnet.assert_not_called()

    def test_a_subnet_needs_a_range(self, client, cloud):
        filled = dict(enough_for("subnets"), cidr="")
        response = client.post(form_at("subnets"), data=filled)
        assert "Subnet range is needed" in response.get_data(as_text=True)
        cloud.network.create_subnet.assert_not_called()

    def test_a_port_belongs_to_a_network(self, client, cloud):
        client.post(form_at("ports"), data=enough_for("ports"))
        assert cloud.network.create_port.call_args.kwargs["network_id"] == (
            CHOICES["network_id"][0]
        )

    def test_a_floating_ip_asks_only_for_a_network(self, client, cloud):
        """It has no name, so the form has nothing else to require."""
        required = [
            e.name
            for e in resources.CATALOGUE["floating-ips"].create_form
            if e.required
        ]
        assert required == ["floating_network_id"]

    def test_and_allocates_from_the_one_chosen(self, client, cloud):
        client.post(form_at("floating-ips"), data=enough_for("floating-ips"))
        assert cloud.network.create_ip.call_args.kwargs[
            "floating_network_id"
        ] == CHOICES["floating_network_id"][0]


class TestFlavorsAndImages:
    def test_a_flavor_disk_of_zero_is_allowed(self, client, cloud):
        """The CLI defaults --disk to 0, meaning the image's own size."""
        client.post(
            form_at("flavors"),
            data={"name": "tiny", "ram": "256", "disk": "0", "vcpus": "1"},
        )
        assert cloud.compute.create_flavor.call_args.kwargs["disk"] == 0

    def test_but_a_flavor_ram_of_zero_is_not(self, client, cloud):
        response = client.post(
            form_at("flavors"),
            data={"name": "tiny", "ram": "0", "disk": "0", "vcpus": "1"},
        )
        assert "1 or more" in response.get_data(as_text=True)
        cloud.compute.create_flavor.assert_not_called()

    def test_an_image_is_created_without_data(self, client, cloud):
        """`image create` with no --file makes a queued image."""
        client.post(form_at("images"), data=enough_for("images"))
        sent = cloud.image._create.call_args.kwargs
        assert sent["disk_format"] == "raw"
        assert sent["container_format"] == "bare"
        assert "file" not in sent and "data" not in sent

    def test_the_cloud_layer_create_is_not_used(self, client, cloud):
        """It treats the submitted name as a path and uploads that file."""
        client.post(form_at("images"), data=enough_for("images"))
        cloud.image.create_image.assert_not_called()

    def test_a_name_that_is_a_path_is_just_a_name(self, client, cloud):
        client.post(
            form_at("images"),
            data=dict(enough_for("images"), name="/etc/hostname"),
        )
        cloud.image.create_image.assert_not_called()
        assert cloud.image._create.call_args.kwargs["name"] == "/etc/hostname"


class TestNumbersThatLookLikeNumbers:
    def test_a_superscript_is_not_a_size(self, client, cloud):
        """str.isdigit() accepts characters int() rejects."""
        assert "²".isdigit() and not "²".isdecimal()
        response = client.post(
            form_at("volumes"), data={"name": "v", "size": "²"}
        )
        assert response.status_code == 200
        assert "whole number" in response.get_data(as_text=True)
        cloud.block_storage.create_volume.assert_not_called()

    def test_an_ordinary_number_still_works(self, client, cloud):
        client.post(form_at("volumes"), data={"name": "v", "size": "7"})
        assert cloud.block_storage.create_volume.call_args.kwargs["size"] == 7

    @pytest.mark.parametrize(
        "given",
        ["²", "9" * 5000, "0x10", "1e3", "", " ", "-4", "four", "4.0"],
    )
    def test_anything_int_will_not_take_is_sent_back(self, client, cloud, given):
        """The conversion decides, not a predicate about the string."""
        response = client.post(
            form_at("volumes"), data={"name": "v", "size": given}
        )
        assert response.status_code == 200
        cloud.block_storage.create_volume.assert_not_called()


class TestServiceRefusals:
    """A 4xx that is not about identity is the service explaining itself."""

    @pytest.mark.parametrize(
        "status, because",
        [
            (400, "malformed"),
            (409, "conflicting state"),
            (413, "quota reached"),
            (422, "unprocessable"),
            (429, "too many requests"),
        ],
    )
    def test_it_comes_back_to_the_form(self, client, cloud, status, because):
        cloud.block_storage.create_volume.side_effect = (
            openstack.exceptions.HttpException(because, http_status=status)
        )
        response = client.post(
            form_at("volumes"), data={"name": "v", "size": "1"}
        )
        assert response.status_code == 200
        assert because in response.get_data(as_text=True)

    @pytest.mark.parametrize("status", [401, 403, 404, 500, 503])
    def test_but_identity_and_outage_keep_their_own_handling(
        self, client, cloud, status
    ):
        cloud.block_storage.create_volume.side_effect = (
            openstack.exceptions.HttpException("no", http_status=status)
        )
        response = client.post(
            form_at("volumes"), data={"name": "v", "size": "1"}
        )
        assert response.status_code != 200
