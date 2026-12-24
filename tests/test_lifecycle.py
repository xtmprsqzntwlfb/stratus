"""Pausing, shelving, rescuing, resizing and rebuilding a server.

`openstack server pause` and the verbs beside it are one call each and
take nothing, so the interest is in which call each makes. Resize and
rebuild are different: one leaves a state that has to be ended, the
other recreates the disk from an image.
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

# What each lifecycle verb must call, taken from the openstackclient
# source rather than from the verb, which does not always spell it.
CALLS = {
    "pause": "pause_server",
    "unpause": "unpause_server",
    "suspend": "suspend_server",
    "resume": "resume_server",
    "lock": "lock_server",
    "unlock": "unlock_server",
    "shelve": "shelve_server",
    "unshelve": "unshelve_server",
    "rescue": "rescue_server",
    "unrescue": "unrescue_server",
}


@pytest.fixture
def cloud(client):
    with client.session_transaction() as session:
        session[auth.CLOUD] = LOGGED_IN
    connection = mock.MagicMock()
    connection.session.get_user_id.return_value = "a-user"
    connection.session.auth.get_access.return_value.project_name = "admin"
    found = mock.MagicMock()
    found.id, found.name, found.status = SERVER, "plum", "ACTIVE"
    found.image.id = "image-old"
    found.to_dict.return_value = {"id": SERVER, "name": "plum"}
    connection.compute.get_server.return_value = found
    connection.compute.servers.return_value = []
    flavor = mock.MagicMock(id="flavor-2")
    flavor.name = "m1.small"
    connection.compute.flavors.return_value = [flavor]
    image = mock.MagicMock(id="image-new")
    image.name = "cirros"
    connection.image.images.return_value = [image]
    with mock.patch("stratus.auth.connection", return_value=connection):
        yield connection


class TestTheLifecycleVerbs:
    @pytest.mark.parametrize("verb, call", sorted(CALLS.items()))
    def test_each_makes_its_own_call(self, client, cloud, verb, call):
        client.post(f"{HERE}/{verb}")
        getattr(cloud.compute, call).assert_called_once_with(
            cloud.compute.get_server.return_value
        )

    @pytest.mark.parametrize("verb", sorted(CALLS))
    def test_none_of_them_asks_for_anything(self, client, cloud, verb):
        """One press, as the CLI is one command with no options."""
        doing = SERVERS.action(verb)
        assert doing.form == ()
        assert doing.confirm == ""

    def test_every_lifecycle_verb_is_declared(self):
        """The table above is the test. An undeclared verb would be
        silently absent from it."""
        declared = {doing.name for doing in SERVERS.actions}
        assert set(CALLS) <= declared

    def test_the_optional_arguments_are_not_sent(self, client, cloud):
        """`server lock --reason` and `server rescue --image` default
        to off, like --force and --hard elsewhere."""
        client.post(f"{HERE}/lock")
        assert cloud.compute.lock_server.call_args.kwargs == {}
        client.post(f"{HERE}/rescue")
        assert cloud.compute.rescue_server.call_args.kwargs == {}


class TestResizing:
    def test_it_asks_for_a_flavor_first(self, client, cloud):
        page = client.post(f"{HERE}/resize").get_data(as_text=True)
        assert 'name="flavor_id"' in page
        assert "m1.small" in page
        cloud.compute.resize_server.assert_not_called()

    def test_a_blank_flavor_never_reaches_nova(self, client, cloud):
        page = client.post(
            f"{HERE}/resize", data={"filled": "resize"}
        ).get_data(as_text=True)
        assert "is needed" in page
        cloud.compute.resize_server.assert_not_called()

    def test_the_flavor_reaches_nova(self, client, cloud):
        client.post(
            f"{HERE}/resize", data={"filled": "resize", "flavor_id": "flavor-2"}
        )
        cloud.compute.resize_server.assert_called_once_with(
            cloud.compute.get_server.return_value, "flavor-2"
        )

    def test_confirming_keeps_the_new_size(self, client, cloud):
        client.post(f"{HERE}/resize-confirm")
        cloud.compute.confirm_server_resize.assert_called_once_with(
            cloud.compute.get_server.return_value
        )

    def test_reverting_puts_it_back(self, client, cloud):
        client.post(f"{HERE}/resize-revert")
        cloud.compute.revert_server_resize.assert_called_once_with(
            cloud.compute.get_server.return_value
        )

    def test_a_server_already_that_size_is_told_so(self, client, cloud):
        """Nova answers 400 to a resize that would change nothing."""
        cloud.compute.resize_server.side_effect = (
            openstack.exceptions.BadRequestException(
                "Resize requires a change in size", http_status=400
            )
        )
        response = client.post(
            f"{HERE}/resize",
            data={"filled": "resize", "flavor_id": "flavor-2"},
            follow_redirects=True,
        )
        assert "requires a change in size" in response.get_data(as_text=True)


class TestRebuilding:
    def test_it_asks_before_recreating_the_disk(self, client, cloud):
        page = client.post(
            f"{HERE}/rebuild", data={"filled": "rebuild", "image_id": "image-new"}
        ).get_data(as_text=True)
        assert "<h1>Rebuild plum?</h1>" in page
        assert "Anything written to a disk that is not a volume is lost" in page
        cloud.compute.rebuild_server.assert_not_called()

    def test_the_chosen_image_reaches_nova(self, client, cloud):
        client.post(
            f"{HERE}/rebuild",
            data={
                "filled": "rebuild",
                "confirmed": "rebuild",
                "image_id": "image-new",
            },
        )
        cloud.compute.rebuild_server.assert_called_once_with(
            cloud.compute.get_server.return_value, "image-new"
        )

    def test_no_image_means_the_one_it_already_runs(self, client, cloud):
        """What `server rebuild` does with no --image."""
        client.post(
            f"{HERE}/rebuild", data={"filled": "rebuild", "confirmed": "rebuild"}
        )
        cloud.compute.rebuild_server.assert_called_once_with(
            cloud.compute.get_server.return_value, "image-old"
        )

    def test_a_volume_booted_server_is_asked_for_one(self, client, cloud):
        """It runs no image, so there is nothing to default to. The
        CLI refuses here rather than guessing."""
        cloud.compute.get_server.return_value.image = None
        response = client.post(
            f"{HERE}/rebuild",
            data={"filled": "rebuild", "confirmed": "rebuild"},
            follow_redirects=True,
        )
        assert "booted from a volume" in response.get_data(as_text=True)
        cloud.compute.rebuild_server.assert_not_called()

    def test_an_image_without_an_id_is_the_same_case(self, client, cloud):
        cloud.compute.get_server.return_value.image.id = None
        response = client.post(
            f"{HERE}/rebuild",
            data={"filled": "rebuild", "confirmed": "rebuild"},
            follow_redirects=True,
        )
        assert "booted from a volume" in response.get_data(as_text=True)
        cloud.compute.rebuild_server.assert_not_called()
