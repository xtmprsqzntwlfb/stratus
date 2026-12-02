"""Creating something, and being told when the form is not enough."""

import operator
import re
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


def enough_for(kind):
    """A form filled in just enough to be accepted."""
    filled = {}
    for entry in resources.CATALOGUE[kind].form:
        if entry.required:
            filled[entry.name] = "4" if entry.kind == "number" else "a-thing"
    return filled


@pytest.fixture
def cloud(client):
    with client.session_transaction() as session:
        session[auth.CLOUD] = LOGGED_IN
    connection = mock.MagicMock()
    connection.session.get_user_id.return_value = "a-user"
    connection.session.auth.get_access.return_value.project_name = "admin"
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

    @pytest.mark.parametrize("kind", NOT_CREATABLE)
    def test_a_kind_that_cannot_be_made_offers_nothing(self, client, cloud, kind):
        page = client.get(f"/projects/{PROJECT}/{kind}").get_data(as_text=True)
        assert f'href="{form_at(kind)}"' not in page

    @pytest.mark.parametrize("kind", NOT_CREATABLE)
    def test_and_its_form_is_not_there_either(self, client, cloud, kind):
        assert client.get(form_at(kind)).status_code == 404
        assert client.post(form_at(kind), data={"name": "x"}).status_code == 404

    def test_new_does_not_shadow_a_thing(self, client, cloud):
        """The static segment wins, so ids still reach the show page."""
        assert client.get(f"/projects/{PROJECT}/volumes/some-id").status_code == 200


@pytest.mark.parametrize("kind", CREATABLE)
class TestTheForm:
    def test_it_asks_for_what_the_cli_asks_for(self, client, cloud, kind):
        page = client.get(form_at(kind)).get_data(as_text=True)
        for entry in resources.CATALOGUE[kind].form:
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
        for entry in resources.CATALOGUE[kind].form:
            if not entry.required:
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
