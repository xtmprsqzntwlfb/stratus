"""One page at a time, because a cloud can hold more than a page."""

import operator
import re
import types
import unittest.mock as mock

import pytest

from stratus import auth, resources

PROJECT = "54766a28ae56492591852dc1b53e9b66"
LOGGED_IN = {
    "auth_url": "https://keystone.test/v3",
    "username": "admin",
    "user_domain_name": "Default",
    "token": "a-token",
}
KINDS = sorted(resources.CATALOGUE)


def index_call(kind):
    probe = mock.MagicMock()
    list(resources.CATALOGUE[kind].index(probe))
    return probe.mock_calls[0][0]


def a_row(kind, n):
    shape = {
        "servers": dict(status="ACTIVE", addresses={}, image=None,
                        flavor=types.SimpleNamespace(original_name="m1.nano", id="f")),
        "images": dict(status="active"),
        "networks": dict(subnet_ids=[]),
        "flavors": dict(ram=1, disk=1, ephemeral=0, vcpus=1, is_public=True),
        "volumes": dict(status="available", size=1, attachments=[]),
    }[kind]
    return types.SimpleNamespace(id=f"id-{n:03}", name=f"thing-{n:03}", **shape)


@pytest.fixture
def cloud(client):
    with client.session_transaction() as session:
        session[auth.CLOUD] = LOGGED_IN
    connection = mock.MagicMock()
    connection.session.get_user_id.return_value = "a-user"
    connection.session.auth.get_access.return_value.project_name = "admin"
    with mock.patch("stratus.auth.connection", return_value=connection):
        yield connection


def holding(cloud, kind, many):
    operator.attrgetter(index_call(kind))(cloud).return_value = [
        a_row(kind, n) for n in range(many)
    ]


def asked(cloud, kind):
    return operator.attrgetter(index_call(kind))(cloud).call_args.kwargs


def rows_on(page):
    body = re.search(r"<tbody>(.*?)</tbody>", page, re.S).group(1)
    return len(re.findall(r"<tr>", body))


def next_link(page):
    found = re.search(r'<a href="([^"]*marker=[^"]*)">Next page</a>', page)
    return found.group(1) if found else None


@pytest.mark.parametrize("kind", KINDS)
class TestEveryKindPages:
    def test_it_asks_for_one_page_and_a_spare(self, client, cloud, kind):
        """The spare says whether there is a next page, without counting."""
        client.application.config["PAGE_SIZE"] = 10
        holding(cloud, kind, 3)
        client.get(f"/projects/{PROJECT}/{kind}")
        assert asked(cloud, kind)["limit"] == 11

    def test_it_tells_the_sdk_to_stop_walking_pages(self, client, cloud, kind):
        """Left alone, openstacksdk fetches every page there is."""
        client.application.config["PAGE_SIZE"] = 10
        holding(cloud, kind, 3)
        client.get(f"/projects/{PROJECT}/{kind}")
        assert asked(cloud, kind)["paginated"] is False

    def test_the_spare_is_not_drawn(self, client, cloud, kind):
        client.application.config["PAGE_SIZE"] = 5
        holding(cloud, kind, 6)
        page = client.get(f"/projects/{PROJECT}/{kind}").get_data(as_text=True)
        assert rows_on(page) == 5

    def test_a_full_page_offers_the_next(self, client, cloud, kind):
        client.application.config["PAGE_SIZE"] = 5
        holding(cloud, kind, 6)
        page = client.get(f"/projects/{PROJECT}/{kind}").get_data(as_text=True)
        assert "marker=id-004" in next_link(page)

    def test_a_last_page_does_not(self, client, cloud, kind):
        client.application.config["PAGE_SIZE"] = 5
        holding(cloud, kind, 5)
        page = client.get(f"/projects/{PROJECT}/{kind}").get_data(as_text=True)
        assert next_link(page) is None

    def test_a_marker_is_passed_along(self, client, cloud, kind):
        client.application.config["PAGE_SIZE"] = 5
        holding(cloud, kind, 3)
        client.get(f"/projects/{PROJECT}/{kind}?marker=id-004")
        assert asked(cloud, kind)["marker"] == "id-004"

    def test_a_later_page_offers_the_way_back(self, client, cloud, kind):
        client.application.config["PAGE_SIZE"] = 5
        holding(cloud, kind, 3)
        page = client.get(f"/projects/{PROJECT}/{kind}?marker=id-004").get_data(
            as_text=True
        )
        assert f'href="/projects/{PROJECT}/{kind}">First page</a>' in page

    def test_the_first_page_does_not(self, client, cloud, kind):
        client.application.config["PAGE_SIZE"] = 5
        holding(cloud, kind, 3)
        page = client.get(f"/projects/{PROJECT}/{kind}").get_data(as_text=True)
        assert "First page" not in page


class TestWhenPagingIsOff:
    def test_no_limit_is_sent(self, client, cloud):
        client.application.config["PAGE_SIZE"] = 0
        holding(cloud, "servers", 3)
        client.get(f"/projects/{PROJECT}/servers")
        sent = asked(cloud, "servers")
        assert "limit" not in sent and "paginated" not in sent

    def test_and_nothing_is_offered(self, client, cloud):
        client.application.config["PAGE_SIZE"] = 0
        holding(cloud, "servers", 50)
        page = client.get(f"/projects/{PROJECT}/servers").get_data(as_text=True)
        assert rows_on(page) == 50
        assert next_link(page) is None


class TestAServiceThatIgnoresTheLimit:
    """Some neutrons do, when the pagination extension is off."""

    def test_everything_it_sent_is_drawn(self, client, cloud):
        client.application.config["PAGE_SIZE"] = 5
        holding(cloud, "networks", 40)
        page = client.get(f"/projects/{PROJECT}/networks").get_data(as_text=True)
        assert rows_on(page) == 40

    def test_and_no_next_page_is_offered(self, client, cloud):
        """It would never move, the marker being ignored as well."""
        client.application.config["PAGE_SIZE"] = 5
        holding(cloud, "networks", 40)
        page = client.get(f"/projects/{PROJECT}/networks").get_data(as_text=True)
        assert next_link(page) is None


class TestTheNextLinkKeepsItsPlace:
    def test_it_carries_the_filters(self, client, cloud):
        client.application.config["PAGE_SIZE"] = 2
        holding(cloud, "servers", 3)
        page = client.get(
            f"/projects/{PROJECT}/servers?name=thing&status=ACTIVE"
        ).get_data(as_text=True)
        onward = next_link(page)
        assert "name=thing" in onward and "status=ACTIVE" in onward

    def test_it_carries_all_projects(self, client, cloud):
        client.application.config["PAGE_SIZE"] = 2
        holding(cloud, "servers", 3)
        page = client.get(
            f"/projects/{PROJECT}/servers?all_projects=1"
        ).get_data(as_text=True)
        assert "all_projects=1" in next_link(page)

    def test_it_does_not_carry_the_old_marker(self, client, cloud):
        client.application.config["PAGE_SIZE"] = 2
        holding(cloud, "servers", 3)
        page = client.get(
            f"/projects/{PROJECT}/servers?marker=id-000"
        ).get_data(as_text=True)
        assert next_link(page).count("marker=") == 1
