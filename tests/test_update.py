"""`openstack <kind> set`: updating what a thing already is."""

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
UPDATABLE = sorted(k for k, r in resources.CATALOGUE.items() if r.updatable)


def call_of(kind, what):
    """Which proxy call a declaration makes, taken from the declaration."""
    probe = mock.MagicMock()
    if what == "update":
        resources.CATALOGUE[kind].update(probe, "an-id", name="x")
    else:
        resources.CATALOGUE[kind].fetch(probe, "an-id")
    return probe.mock_calls[0][0]


def at(kind, item="an-id"):
    return f"/projects/{PROJECT}/{kind}/{item}/update"


def as_it_is(kind):
    """The thing the cloud already holds, with every updatable field filled.

    A mock rather than a namespace, because the show page asks it for a
    to_dict. Attributes are set after construction: MagicMock(name=...)
    names the mock instead of giving it one.
    """
    thing = mock.MagicMock(is_public=True)
    thing.id = "an-id"
    thing.name = "old-name"
    held = {"id": "an-id", "name": "old-name"}
    for entry in resources.CATALOGUE[kind].update_form:
        setattr(thing, entry.name, f"old-{entry.name}")
        held[entry.name] = f"old-{entry.name}"
    thing.to_dict.return_value = held
    return thing


def updated(kind):
    """A form filled in with something different."""
    return {
        entry.name: f"new-{entry.name}"
        for entry in resources.CATALOGUE[kind].update_form
    }


@pytest.fixture
def cloud(client):
    with client.session_transaction() as session:
        session[auth.CLOUD] = LOGGED_IN
    connection = mock.MagicMock()
    connection.session.get_user_id.return_value = "a-user"
    connection.session.auth.get_access.return_value.project_name = "admin"
    for kind in UPDATABLE:
        operator.attrgetter(call_of(kind, "fetch"))(connection).return_value = (
            as_it_is(kind)
        )
    with mock.patch("stratus.auth.connection", return_value=connection):
        yield connection


def sent(cloud, kind):
    return operator.attrgetter(call_of(kind, "update"))(cloud).call_args


@pytest.mark.parametrize("kind", UPDATABLE)
class TestTheForm:
    def test_the_page_offers_it(self, client, cloud, kind):
        page = client.get(f"/projects/{PROJECT}/{kind}/an-id").get_data(as_text=True)
        assert at(kind) in page

    def test_it_starts_as_things_already_are(self, client, cloud, kind):
        page = client.get(at(kind)).get_data(as_text=True)
        for entry in resources.CATALOGUE[kind].update_form:
            assert f'value="old-{entry.name}"' in page

    def test_it_asks_only_for_what_the_cli_can_set(self, client, cloud, kind):
        page = client.get(at(kind)).get_data(as_text=True)
        # The logout form is first on the page; this one is the set form.
        form = re.search(r'<form class="login".*?</form>', page, re.S).group(0)
        asked = set(re.findall(r'name="(\w+)"', form)) - {"csrf_token"}
        assert asked == {e.name for e in resources.CATALOGUE[kind].update_form}

    def test_saving_sends_what_was_typed(self, client, cloud, kind):
        client.post(at(kind), data=updated(kind))
        args, attrs = sent(cloud, kind)
        assert args[0] == "an-id"
        for entry in resources.CATALOGUE[kind].update_form:
            assert attrs[entry.name] == f"new-{entry.name}"

    def test_afterwards_you_land_back_on_the_thing(self, client, cloud, kind):
        response = client.post(at(kind), data=updated(kind))
        assert response.headers["Location"] == f"/projects/{PROJECT}/{kind}/an-id"

    def test_it_needs_a_token(self, client, cloud, kind):
        response = client.post(at(kind), data=updated(kind), csrf_token=False)
        assert response.status_code == 400
        operator.attrgetter(call_of(kind, "update"))(cloud).assert_not_called()

    def test_a_refusal_comes_back_to_the_form(self, client, cloud, kind):
        operator.attrgetter(call_of(kind, "update"))(cloud).side_effect = (
            openstack.exceptions.BadRequestException("no good", http_status=400)
        )
        response = client.post(at(kind), data=updated(kind))
        assert response.status_code == 200
        assert "no good" in response.get_data(as_text=True)

    def test_an_outage_is_still_an_outage(self, client, cloud, kind):
        operator.attrgetter(call_of(kind, "update"))(cloud).side_effect = (
            keystoneauth1.exceptions.ConnectFailure("refused")
        )
        assert client.post(at(kind), data=updated(kind)).status_code == 503

    def test_a_thing_that_is_not_there_is_not_found(self, client, cloud, kind):
        operator.attrgetter(call_of(kind, "fetch"))(cloud).side_effect = (
            openstack.exceptions.NotFoundException("gone")
        )
        assert client.get(at(kind)).status_code == 404


class TestClearing:
    """Emptying a box means unset it, which is not the same as omitting it."""

    def test_an_emptied_optional_field_is_sent_as_empty(self, client, cloud):
        filled = dict(updated("servers"), description="")
        client.post(at("servers"), data=filled)
        assert sent(cloud, "servers")[1]["description"] == ""

    def test_but_a_required_one_is_refused(self, client, cloud):
        filled = dict(updated("servers"), name="")
        response = client.post(at("servers"), data=filled)
        assert "is needed" in response.get_data(as_text=True)
        cloud.compute.update_server.assert_not_called()

    def test_creating_still_omits_a_blank_rather_than_clearing(
        self, client, cloud
    ):
        """The other form means something different by the same blank."""
        cloud.network.create_network.return_value = types.SimpleNamespace(
            id="new-id", name="a-thing"
        )
        client.post(
            f"/projects/{PROJECT}/networks/create",
            data={"name": "a-thing", "description": ""},
        )
        assert "description" not in cloud.network.create_network.call_args.kwargs


def test_a_kind_cannot_be_set_in_ways_it_does_not_declare(client, cloud):
    """Images have only a name; a description posted at one is ignored."""
    client.post(at("images"), data={"name": "new-name", "description": "sneaky"})
    assert "description" not in sent(cloud, "images")[1]


def test_stopping_a_server_still_works(client, cloud):
    """`set` is a static segment beside the <action> rule. Both must route."""
    assert client.post(f"/projects/{PROJECT}/servers/an-id/stop").status_code == 302
    cloud.compute.stop_server.assert_called_once_with(
        cloud.compute.get_server.return_value
    )
