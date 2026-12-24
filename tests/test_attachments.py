"""Joining a server to a floating IP, a volume or a security group.

`openstack server add floating ip` and the five commands beside it. Each
takes a resource of another kind, so each form offers the candidates
rather than asking for an id. Which candidates is the point: attaching
offers what is free, detaching offers what this server already has.
"""

import unittest.mock as mock

import openstack.exceptions
import pytest

from stratus import auth, resources

PROJECT = "54766a28ae56492591852dc1b53e9b66"
SERVER = "9ea4b48b-6421-4e1d-8be7-a5ee7b8d654c"
HERE = f"/projects/{PROJECT}/servers/{SERVER}"
LOGGED_IN = {
    "auth_url": "https://keystone.test/v3",
    "username": "admin",
    "user_domain_name": "Default",
    "token": "a-token",
}
SERVERS = resources.CATALOGUE["servers"]
# Named rather than filtered on "has a form", which now also catches
# resize and rebuild. Those collect a value too, but join the server
# to nothing.
ATTACHMENTS = [
    "add-floating-ip",
    "remove-floating-ip",
    "add-volume",
    "remove-volume",
    "add-security-group",
    "remove-security-group",
]


def a_port(identifier, **over):
    return mock.MagicMock(id=identifier, **over)


def an_ip(identifier, address, port_id=None):
    ip = mock.MagicMock(id=identifier, port_id=port_id)
    ip.floating_ip_address = address
    return ip


def a_volume(identifier, name, status="available", attachments=()):
    volume = mock.MagicMock(id=identifier, status=status, attachments=list(attachments))
    volume.name = name
    return volume


@pytest.fixture
def cloud(client):
    with client.session_transaction() as session:
        session[auth.CLOUD] = LOGGED_IN
    connection = mock.MagicMock()
    connection.session.get_user_id.return_value = "a-user"
    connection.session.auth.get_access.return_value.project_name = "admin"
    found = mock.MagicMock()
    found.id, found.name = SERVER, "plum"
    found.security_groups = [{"name": "default"}, {"name": "web"}]
    found.to_dict.return_value = {"id": SERVER, "name": "plum"}
    connection.compute.get_server.return_value = found
    connection.compute.servers.return_value = []
    connection.network.ports.return_value = [a_port("port-1")]
    connection.network.ips.return_value = [
        an_ip("fip-free", "10.0.0.5"),
        an_ip("fip-here", "10.0.0.6", port_id="port-1"),
        an_ip("fip-elsewhere", "10.0.0.7", port_id="port-9"),
    ]
    connection.block_storage.volumes.return_value = [
        a_volume("vol-free", "spare"),
        a_volume(
            "vol-here",
            "data",
            status="in-use",
            attachments=[{"server_id": SERVER, "device": "/dev/vdb"}],
        ),
        a_volume(
            "vol-elsewhere",
            "theirs",
            status="in-use",
            attachments=[{"server_id": "another", "device": "/dev/vdb"}],
        ),
    ]
    connection.network.security_groups.return_value = [
        mock.MagicMock(id="group-1", **{"name": "default"}),
    ]
    with mock.patch("stratus.auth.connection", return_value=connection):
        yield connection


def form_for(client, action, cloud):
    """Open an action's form, which is the first POST to it."""
    return client.post(f"{HERE}/{action}").get_data(as_text=True)


class TestTheyAreOffered:
    @pytest.mark.parametrize("action", ATTACHMENTS)
    def test_the_show_page_carries_a_button(self, client, cloud, action):
        page = client.get(HERE).get_data(as_text=True)
        assert f'action="{HERE}/{action}"' in page

    @pytest.mark.parametrize("action", ATTACHMENTS)
    def test_the_form_comes_before_the_cloud_is_touched(
        self, client, cloud, action
    ):
        response = client.post(f"{HERE}/{action}")
        assert response.status_code == 200
        assert "<select" in response.get_data(as_text=True)
        cloud.network.update_ip.assert_not_called()
        cloud.compute.create_volume_attachment.assert_not_called()
        cloud.compute.add_security_group_to_server.assert_not_called()

    @pytest.mark.parametrize("action", ATTACHMENTS)
    def test_nothing_chosen_comes_back_to_the_form(self, client, cloud, action):
        response = client.post(f"{HERE}/{action}", data={"filled": action})
        assert "is needed" in response.get_data(as_text=True)

    @pytest.mark.parametrize("action", ATTACHMENTS)
    def test_it_needs_a_token(self, client, cloud, action):
        response = client.post(f"{HERE}/{action}", csrf_token=False)
        assert response.status_code == 400


class TestWhatThePickersOffer:
    """Attaching offers what is free. Detaching offers what is here."""

    def test_a_floating_ip_to_attach_is_one_that_reaches_nothing(
        self, client, cloud
    ):
        page = form_for(client, "add-floating-ip", cloud)
        assert "10.0.0.5" in page
        assert "10.0.0.6" not in page
        assert "10.0.0.7" not in page

    def test_a_floating_ip_to_remove_is_one_reaching_this_server(
        self, client, cloud
    ):
        page = form_for(client, "remove-floating-ip", cloud)
        assert "10.0.0.6" in page
        assert "10.0.0.5" not in page
        # Attached, but to somebody else's port.
        assert "10.0.0.7" not in page

    def test_a_volume_to_attach_is_an_available_one(self, client, cloud):
        page = form_for(client, "add-volume", cloud)
        assert "spare" in page
        assert "theirs" not in page

    def test_a_volume_to_remove_is_one_attached_here(self, client, cloud):
        page = form_for(client, "remove-volume", cloud)
        assert "data" in page
        assert "spare" not in page
        assert "theirs" not in page

    def test_the_named_six_are_all_of_them(self):
        """Guards the list above against a seventh going untested."""
        joining = {
            doing.name
            for doing in SERVERS.actions
            if doing.name.startswith(("add-", "remove-"))
        }
        assert joining == set(ATTACHMENTS)

    def test_a_group_to_remove_is_one_the_server_carries(self, client, cloud):
        """Nova sends these with the server, so nothing is asked for them."""
        page = form_for(client, "remove-security-group", cloud)
        assert "web" in page
        cloud.network.security_groups.assert_not_called()

    def test_a_group_to_add_is_any_in_the_project(self, client, cloud):
        page = form_for(client, "add-security-group", cloud)
        assert "default" in page
        cloud.network.security_groups.assert_called_once()

    def test_and_only_in_this_project(self, client, cloud):
        """Neutron shows an administrator every project's groups, and
        most clouds call one of them default. An unnarrowed picker
        offers several entries reading the same word."""
        cloud.current_project_id = PROJECT
        form_for(client, "add-security-group", cloud)
        sent = cloud.network.security_groups.call_args.kwargs
        assert sent == {"project_id": PROJECT}

    def test_a_volume_with_no_name_is_offered_by_id(self, client, cloud):
        cloud.block_storage.volumes.return_value = [a_volume("vol-bare", None)]
        page = form_for(client, "add-volume", cloud)
        assert 'value="vol-bare"' in page


class TestAttachingAFloatingIp:
    def test_it_goes_to_the_server_s_port(self, client, cloud):
        client.post(
            f"{HERE}/add-floating-ip",
            data={"filled": "add-floating-ip", "floating_ip_id": "fip-free"},
        )
        cloud.network.ports.assert_called_with(device_id=SERVER)
        cloud.network.update_ip.assert_called_once_with(
            "fip-free", port_id="port-1"
        )

    def test_each_port_is_tried_until_one_takes_it(self, client, cloud):
        """Only some ports reach an external network, and neutron 404s
        on the others. The CLI walks them in turn."""
        cloud.network.ports.return_value = [a_port("port-1"), a_port("port-2")]
        cloud.network.update_ip.side_effect = [
            openstack.exceptions.NotFoundException("no gateway"),
            mock.MagicMock(),
        ]
        client.post(
            f"{HERE}/add-floating-ip",
            data={"filled": "add-floating-ip", "floating_ip_id": "fip-free"},
        )
        tried = [call.kwargs["port_id"] for call in cloud.network.update_ip.mock_calls]
        assert tried == ["port-1", "port-2"]

    def test_neutron_says_why_when_no_port_takes_it(self, client, cloud):
        """The CLI prints this. A blank 404 page would lose it.

        Neutron's wording names the network and the subnet that cannot
        reach it, which is the only thing that explains the refusal.
        """
        cloud.network.ports.return_value = [a_port("port-1"), a_port("port-2")]
        cloud.network.update_ip.side_effect = (
            openstack.exceptions.NotFoundException(
                "External network a is not reachable from subnet b."
            )
        )
        response = client.post(
            f"{HERE}/add-floating-ip",
            data={"filled": "add-floating-ip", "floating_ip_id": "fip-free"},
            follow_redirects=True,
        )
        assert response.status_code == 200
        assert "is not reachable from subnet b" in response.get_data(as_text=True)

    def test_a_server_with_no_port_is_told_so_rather_than_asked(
        self, client, cloud
    ):
        cloud.network.ports.return_value = []
        response = client.post(
            f"{HERE}/add-floating-ip",
            data={"filled": "add-floating-ip", "floating_ip_id": "fip-free"},
            follow_redirects=True,
        )
        assert "no port to attach a floating IP to" in response.get_data(
            as_text=True
        )
        cloud.network.update_ip.assert_not_called()


class TestRemovingAFloatingIp:
    def test_it_is_released_from_whatever_it_reaches(self, client, cloud):
        client.post(
            f"{HERE}/remove-floating-ip",
            data={"filled": "remove-floating-ip", "floating_ip_id": "fip-here"},
        )
        cloud.network.update_ip.assert_called_once_with("fip-here", port_id=None)


class TestVolumes:
    def test_attaching_sends_the_volume_id_nova_expects(self, client, cloud):
        client.post(
            f"{HERE}/add-volume",
            data={"filled": "add-volume", "volume_id": "vol-free"},
        )
        cloud.compute.create_volume_attachment.assert_called_once_with(
            cloud.compute.get_server.return_value, volumeId="vol-free", device=None
        )

    def test_a_device_is_sent_where_one_was_given(self, client, cloud):
        client.post(
            f"{HERE}/add-volume",
            data={
                "filled": "add-volume",
                "volume_id": "vol-free",
                "device": "/dev/vdc",
            },
        )
        sent = cloud.compute.create_volume_attachment.call_args.kwargs
        assert sent["device"] == "/dev/vdc"

    def test_the_question_says_what_is_leaving_what(self, client, cloud):
        """"Remove volume plum?" reads as though the volume were plum."""
        page = client.post(
            f"{HERE}/remove-volume",
            data={"filled": "remove-volume", "volume_id": "vol-here"},
        ).get_data(as_text=True)
        assert "<h1>Remove a volume from plum?</h1>" in page

    def test_detaching_asks_first(self, client, cloud):
        """Pulling a disk out of a running server deserves a question."""
        response = client.post(
            f"{HERE}/remove-volume",
            data={"filled": "remove-volume", "volume_id": "vol-here"},
        )
        assert "filesystem on it damaged" in response.get_data(as_text=True)
        cloud.compute.delete_volume_attachment.assert_not_called()

    def test_and_then_detaches(self, client, cloud):
        client.post(
            f"{HERE}/remove-volume",
            data={
                "filled": "remove-volume",
                "confirmed": "remove-volume",
                "volume_id": "vol-here",
            },
        )
        cloud.compute.delete_volume_attachment.assert_called_once_with(
            cloud.compute.get_server.return_value,
            "vol-here",
            ignore_missing=False,
        )

    def test_the_choice_survives_the_question(self, client, cloud):
        """The volume is picked before the question, so it travels through."""
        page = client.post(
            f"{HERE}/remove-volume",
            data={"filled": "remove-volume", "volume_id": "vol-here"},
        ).get_data(as_text=True)
        assert 'name="volume_id"' in page
        assert 'value="vol-here"' in page


class TestSecurityGroups:
    def test_adding_one_sends_the_id_the_picker_offered(self, client, cloud):
        client.post(
            f"{HERE}/add-security-group",
            data={"filled": "add-security-group", "group": "group-1"},
        )
        cloud.compute.add_security_group_to_server.assert_called_once_with(
            cloud.compute.get_server.return_value, "group-1"
        )

    def test_removing_one_asks_first(self, client, cloud):
        response = client.post(
            f"{HERE}/remove-security-group",
            data={"filled": "remove-security-group", "group": "web"},
        )
        assert "will stop being allowed" in response.get_data(as_text=True)
        cloud.compute.remove_security_group_from_server.assert_not_called()

    def test_and_then_removes_it(self, client, cloud):
        client.post(
            f"{HERE}/remove-security-group",
            data={
                "filled": "remove-security-group",
                "confirmed": "remove-security-group",
                "group": "web",
            },
        )
        cloud.compute.remove_security_group_from_server.assert_called_once_with(
            cloud.compute.get_server.return_value, "web"
        )


class TestWhenTheCloudObjects:
    def test_a_refusal_comes_back_as_a_message(self, client, cloud):
        """Nova 400s a volume that is not attached to this server."""
        cloud.compute.create_volume_attachment.side_effect = (
            openstack.exceptions.BadRequestException(
                "Invalid volume: already attached", http_status=400
            )
        )
        response = client.post(
            f"{HERE}/add-volume",
            data={"filled": "add-volume", "volume_id": "vol-free"},
            follow_redirects=True,
        )
        assert "already attached" in response.get_data(as_text=True)

    def test_an_outage_while_offering_leaves_the_form_standing(
        self, client, cloud
    ):
        """A picker is an enrichment: cinder being down empties it."""
        cloud.block_storage.volumes.side_effect = (
            openstack.exceptions.ServiceDiscoveryException("gone")
        )
        response = client.post(f"{HERE}/add-volume")
        assert response.status_code == 200
        assert "<select" in response.get_data(as_text=True)
