"""Doing something, and proving the form came from here."""

import operator
import re
import unittest.mock as mock

import keystoneauth1.exceptions
import openstack.exceptions
import pytest

from stratus import auth, csrf, resources

PROJECT = "54766a28ae56492591852dc1b53e9b66"
SERVER = "9ea4b48b-6421-4e1d-8be7-a5ee7b8d654c"
LOGGED_IN = {
    "auth_url": "https://keystone.test/v3",
    "username": "admin",
    "user_domain_name": "Default",
    "token": "a-token",
}
SERVERS = resources.CATALOGUE["servers"]
SERVER_ACTIONS = SERVERS.actions
# Verbs that act at once, verbs that ask a question first, and verbs
# that collect values first. They behave differently enough to deserve
# different tests. An attachment does both: it collects and, where it
# breaks something, asks.
VERBS = [
    doing.name for doing in SERVER_ACTIONS if not doing.confirm and not doing.form
]
ASKING = [
    doing.name for doing in SERVER_ACTIONS if doing.confirm and not doing.form
]
COLLECTING = [doing.name for doing in SERVER_ACTIONS if doing.form]


@pytest.fixture
def cloud(client):
    with client.session_transaction() as session:
        session[auth.CLOUD] = LOGGED_IN
    connection = mock.MagicMock()
    connection.session.get_user_id.return_value = "a-user"
    connection.session.auth.get_access.return_value.project_name = "admin"
    found = mock.MagicMock()
    found.id, found.name = SERVER, "plum"
    found.status = "ACTIVE"
    found.to_dict.return_value = {"id": SERVER, "name": "plum"}
    connection.compute.get_server.return_value = found
    connection.compute.servers.return_value = []
    with mock.patch("stratus.auth.connection", return_value=connection):
        yield connection


def url(action, kind="servers", item=SERVER):
    return f"/projects/{PROJECT}/{kind}/{item}/{action}"


def acted(cloud, verb):
    """The proxy call this verb makes, per its own declaration.

    Probed rather than spelled out from the verb. Most are the verb
    with _server after it, but resize-confirm calls
    confirm_server_resize, so the name cannot be derived.
    """
    probe = mock.MagicMock()
    resources.CATALOGUE["servers"].action(verb).perform(probe, mock.MagicMock())
    return operator.attrgetter(probe.mock_calls[0][0])(cloud)


class TestTheGuard:
    def test_a_post_without_a_token_is_turned_away(self, client, cloud):
        response = client.post(url("stop"), csrf_token=False)
        assert response.status_code == 400
        cloud.compute.stop_server.assert_not_called()

    def test_a_post_with_somebody_else_s_token_is_too(self, client, cloud):
        response = client.post(url("stop"), data={csrf.FIELD: "a-token-i-made-up"})
        assert response.status_code == 400
        cloud.compute.stop_server.assert_not_called()

    def test_the_right_token_gets_through(self, client, cloud):
        assert client.post(url("stop")).status_code == 302
        cloud.compute.stop_server.assert_called_once_with(
            cloud.compute.get_server.return_value
        )

    def test_logging_out_needs_one_as_well(self, client, cloud):
        assert client.post("/logout", csrf_token=False).status_code == 400
        with client.session_transaction() as session:
            assert auth.CLOUD in session

    def test_logging_in_needs_one_as_well(self, client):
        assert client.post("/login", data={"username": "demo"}, csrf_token=False).status_code == 400

    def test_a_get_needs_none(self, client, cloud):
        assert client.get(f"/projects/{PROJECT}/servers").status_code == 200

    def test_the_refusal_says_what_to_do(self, client, cloud):
        page = client.post(url("stop"), csrf_token=False).get_data(as_text=True)
        assert "expired" in page
        assert "Nothing was done" in page

    def test_every_form_carries_one(self, client, cloud):
        """A form without it is a button that cannot work."""
        for page in (
            client.get(f"/projects/{PROJECT}/servers/{SERVER}"),
            client.get(f"/projects/{PROJECT}/servers"),
        ):
            body = page.get_data(as_text=True)
            posting = len(re.findall(r'<form[^>]*method="post"', body))
            assert posting  # there is something to check
            assert posting == body.count('name="csrf_token"')

    def test_the_token_does_not_survive_a_login(self, client, keystone_granted):
        """Nothing crosses that boundary, a stale secret least of all."""
        before = client.token()
        client.post(
            "/login",
            data={
                "auth_url": "https://keystone.test/v3",
                "username": "demo",
                "password": "swordfish",
                "user_domain_name": "Default",
                csrf.FIELD: before,
            },
        )
        with client.session_transaction() as session:
            assert session.get(csrf.FIELD) != before


@pytest.fixture
def keystone_granted():
    import datetime

    granted = mock.Mock(
        auth_token="a-token",
        expires=datetime.datetime.now(datetime.timezone.utc)
        + datetime.timedelta(hours=1),
    )
    with mock.patch(
        "keystoneauth1.identity.base.BaseIdentityPlugin.get_access",
        return_value=granted,
    ):
        yield


@pytest.mark.parametrize("verb", VERBS)
class TestThePowerVerbs:
    def test_it_reaches_the_cloud(self, client, cloud, verb):
        client.post(url(verb))
        assert acted(cloud, verb).called

    def test_it_sends_you_back_to_the_thing(self, client, cloud, verb):
        response = client.post(url(verb))
        assert response.headers["Location"] == f"/projects/{PROJECT}/servers/{SERVER}"

    def test_it_says_what_it_did_by_name(self, client, cloud, verb):
        """The message names the server, not the id that was in the URL."""
        page = client.post(url(verb), follow_redirects=True).get_data(as_text=True)
        said = re.search(r'<p class="flash done">(.*?)</p>', page, re.S)
        assert said and "plum" in said.group(1)

    def test_the_thing_is_looked_up_first(self, client, cloud, verb):
        """As the CLI resolves a name before acting, so a bad id is a 404."""
        cloud.compute.get_server.side_effect = (
            openstack.exceptions.NotFoundException("gone")
        )
        assert client.post(url(verb)).status_code == 404
        assert not acted(cloud, verb).called

    def test_a_refusal_is_reported_not_raised(self, client, cloud, verb):
        """Nova says 409 for a verb that does not apply. Not a bug."""
        acted(cloud, verb).side_effect = (
            openstack.exceptions.ConflictException("no", http_status=409)
        )
        response = client.post(url(verb), follow_redirects=True)
        assert response.status_code == 200
        assert "was refused" in response.get_data(as_text=True)

    def test_a_bad_request_is_reported_too(self, client, cloud, verb):
        acted(cloud, verb).side_effect = (
            openstack.exceptions.BadRequestException("no", http_status=400)
        )
        assert client.post(url(verb), follow_redirects=True).status_code == 200

    def test_a_real_outage_is_still_an_outage(self, client, cloud, verb):
        acted(cloud, verb).side_effect = (
            keystoneauth1.exceptions.ConnectFailure("refused")
        )
        assert client.post(url(verb)).status_code == 503

    def test_an_expired_token_still_ends_the_session(self, client, cloud, verb):
        acted(cloud, verb).side_effect = (
            keystoneauth1.exceptions.Unauthorized()
        )
        assert client.post(url(verb)).headers["Location"] == "/login"


# Every kind and a verb it does not declare. Each pair must be refused,
# whichever kinds the registry grows.
UNDECLARED = [
    (kind, verb)
    for kind, resource in resources.CATALOGUE.items()
    for verb in ("start", "stop", "reboot", "delete", "destroy")
    if resource.action(verb) is None
]


class TestWhatIsNotOffered:
    @pytest.mark.parametrize("kind, verb", UNDECLARED, ids=lambda v: str(v))
    def test_a_verb_a_kind_does_not_have_is_not_found(
        self, client, cloud, kind, verb
    ):
        """A volume has no power switch, however the URL is spelled."""
        assert client.post(url(verb, kind=kind, item="an-id")).status_code == 404

    def test_there_are_such_pairs_to_check(self):
        """Guards the list above against quietly becoming empty."""
        assert UNDECLARED

    def test_every_action_belongs_to_one_of_the_three_groups(self):
        """A new action is tested somewhere, not skipped by all of them.

        The groups above are each a filter over the same tuple, so an
        action matching none of them would run no tests at all. Those
        that collect values are covered in test_attachments.py.
        """
        grouped = VERBS + ASKING + COLLECTING
        assert sorted(grouped) == sorted(doing.name for doing in SERVER_ACTIONS)
        assert len(grouped) == len(set(grouped))


class TestOtherWaysIn:
    def test_an_invented_verb_is_not_found(self, client, cloud):
        assert client.post(url("destroy")).status_code == 404
        cloud.compute.delete_server.assert_not_called()

    def test_an_action_cannot_be_reached_by_get(self, client, cloud):
        assert client.get(url("stop")).status_code == 405

    def test_an_action_needs_a_login(self, app):
        anonymous = app.test_client()
        response = anonymous.post(url("stop"))
        assert response.headers["Location"].startswith("/login")


@pytest.mark.parametrize("verb", ASKING)
class TestWhatCannotBeUndone:
    def test_it_asks_before_doing_anything(self, client, cloud, verb):
        response = client.post(url(verb))
        assert response.status_code == 200  # a page, not a redirect
        getattr(cloud.compute, f"{verb}_server").assert_not_called()

    def test_the_question_names_the_thing_and_says_it_is_final(
        self, client, cloud, verb
    ):
        page = client.post(url(verb)).get_data(as_text=True)
        assert "plum" in page
        assert "cannot be undone" in page

    def test_the_question_offers_a_way_out(self, client, cloud, verb):
        page = client.post(url(verb)).get_data(as_text=True)
        assert f'href="/projects/{PROJECT}/servers/{SERVER}"' in page

    def test_answering_it_does_the_thing(self, client, cloud, verb):
        client.post(url(verb), data={"confirmed": verb})
        getattr(cloud.compute, f"{verb}_server").assert_called_once_with(
            cloud.compute.get_server.return_value
        )

    def test_a_confirmation_of_something_else_does_not_count(
        self, client, cloud, verb
    ):
        """Otherwise one answered question answers all of them."""
        client.post(url(verb), data={"confirmed": "stop"})
        getattr(cloud.compute, f"{verb}_server").assert_not_called()

    def test_the_question_still_needs_a_token(self, client, cloud, verb):
        response = client.post(
            url(verb), data={"confirmed": verb}, csrf_token=False
        )
        assert response.status_code == 400
        getattr(cloud.compute, f"{verb}_server").assert_not_called()

    def test_afterwards_you_land_on_the_listing(self, client, cloud, verb):
        """There is no page for the thing any more."""
        response = client.post(url(verb), data={"confirmed": verb})
        assert response.headers["Location"] == f"/projects/{PROJECT}/servers"

    def test_but_a_refusal_leaves_you_where_you_were(self, client, cloud, verb):
        acted(cloud, verb).side_effect = (
            openstack.exceptions.ConflictException("no", http_status=409)
        )
        response = client.post(url(verb), data={"confirmed": verb})
        assert response.headers["Location"] == (
            f"/projects/{PROJECT}/servers/{SERVER}"
        )

    def test_it_says_what_it_did(self, client, cloud, verb):
        page = client.post(
            url(verb), data={"confirmed": verb}, follow_redirects=True
        ).get_data(as_text=True)
        said = re.search(r'<p class="flash done">(.*?)</p>', page, re.S)
        assert said and "plum" in said.group(1)


def test_the_button_is_on_the_page(client, cloud):
    page = client.get(f"/projects/{PROJECT}/servers/{SERVER}").get_data(as_text=True)
    for doing in SERVERS.offered_for(cloud.compute.get_server.return_value):
        assert f"/servers/{SERVER}/{doing.name}" in page
        assert f">{doing.label}<" in page


class TestAVerbThatFinishesSomething:
    """Confirming or reverting a resize applies in one state only.

    Every other verb is offered whatever the state, as the CLI offers
    it, and nova explains any it will not do. These two are different:
    they end a state the resize began, and outside it there is nothing
    for them to end.
    """

    FINISHING = ["resize-confirm", "resize-revert"]

    def page(self, client, cloud, status):
        cloud.compute.get_server.return_value.status = status
        return client.get(
            f"/projects/{PROJECT}/servers/{SERVER}"
        ).get_data(as_text=True)

    @pytest.mark.parametrize("verb", FINISHING)
    def test_it_is_offered_while_the_resize_is_unconfirmed(
        self, client, cloud, verb
    ):
        assert f"/servers/{SERVER}/{verb}" in self.page(
            client, cloud, "VERIFY_RESIZE"
        )

    @pytest.mark.parametrize("verb", FINISHING)
    def test_and_not_at_any_other_time(self, client, cloud, verb):
        assert f"/servers/{SERVER}/{verb}" not in self.page(
            client, cloud, "ACTIVE"
        )

    @pytest.mark.parametrize("verb", FINISHING)
    def test_but_the_route_still_answers(self, client, cloud, verb):
        """Withheld from the page, not forbidden. The CLI would allow
        it, and nova is the one that decides."""
        cloud.compute.get_server.return_value.status = "ACTIVE"
        assert client.post(url(verb)).status_code == 302
        assert acted(cloud, verb).called

    @pytest.mark.parametrize("verb", FINISHING)
    def test_a_status_nova_did_not_send_withholds_it(self, client, cloud, verb):
        """Reading .upper() off None would be an error on the page."""
        assert f"/servers/{SERVER}/{verb}" not in self.page(client, cloud, None)

    def test_the_ordinary_verbs_are_offered_whatever_the_state(
        self, client, cloud
    ):
        page = self.page(client, cloud, "SHELVED_OFFLOADED")
        for verb in ("start", "stop", "pause", "shelve", "rescue"):
            assert f"/servers/{SERVER}/{verb}" in page


class TestAMessageDoesNotLinger:
    """A message about something done describes a cloud already moving on."""

    def refresh_in(self, page):
        found = re.search(
            r'<meta http-equiv="refresh" content="(\d+)"', page
        )
        return int(found.group(1)) if found else None

    def test_a_page_reporting_something_done_reloads_itself(self, client, cloud):
        page = client.post(url("stop"), follow_redirects=True).get_data(as_text=True)
        assert "flash done" in page
        assert self.refresh_in(page) == 5

    def test_the_delay_is_a_setting(self, app, client, cloud):
        app.config["MESSAGE_SECONDS"] = 2
        page = client.post(url("stop"), follow_redirects=True).get_data(as_text=True)
        assert self.refresh_in(page) == 2

    def test_the_reload_brings_back_a_page_with_no_message(self, client, cloud):
        client.post(url("stop"))
        first = client.get(f"/projects/{PROJECT}/servers/{SERVER}").get_data(
            as_text=True
        )
        assert "flash done" in first
        # What the browser fetches a few seconds later.
        second = client.get(f"/projects/{PROJECT}/servers/{SERVER}").get_data(
            as_text=True
        )
        assert "flash done" not in second
        assert self.refresh_in(second) is None

    def test_an_ordinary_page_does_not_reload(self, client, cloud):
        page = client.get(f"/projects/{PROJECT}/servers").get_data(as_text=True)
        assert self.refresh_in(page) is None

    def test_a_refusal_stays_until_it_is_read(self, client, cloud):
        """Reloading would clear something the reader has to act on."""
        cloud.compute.stop_server.side_effect = (
            openstack.exceptions.ConflictException("no", http_status=409)
        )
        page = client.post(url("stop"), follow_redirects=True).get_data(as_text=True)
        assert "was refused" in page
        assert self.refresh_in(page) is None

    def test_a_bad_login_does_not_reload_the_form_away(self, client):
        """It would throw away whatever had been typed into it."""
        with mock.patch(
            "keystoneauth1.identity.base.BaseIdentityPlugin.get_access",
            side_effect=keystoneauth1.exceptions.Unauthorized(),
        ):
            page = client.post(
                "/login",
                data={
                    "auth_url": "https://keystone.test/v3",
                    "username": "demo",
                    "password": "wrong",
                    "user_domain_name": "Default",
                },
            ).get_data(as_text=True)
        assert "rejected those credentials" in page
        assert self.refresh_in(page) is None

    def test_a_service_outage_notice_does_not_reload(self, client, cloud):
        """It would retry a dead service every few seconds, forever."""
        cloud.compute.servers.return_value = [
            mock.MagicMock(
                id="s-1", name="plum", status="ACTIVE", addresses={},
                image=mock.MagicMock(id="img-1"),
                flavor=mock.MagicMock(original_name="m1.nano", id="42"),
            )
        ]
        cloud.image.get_image.side_effect = (
            keystoneauth1.exceptions.ConnectFailure("refused")
        )
        page = client.get(f"/projects/{PROJECT}/servers").get_data(as_text=True)
        assert "Shown without" in page
        assert self.refresh_in(page) is None


DELETABLE = sorted(
    kind for kind, r in resources.CATALOGUE.items() if r.action("delete")
)


def delete_call(kind):
    """Which proxy call this kind's delete makes, per its declaration."""
    probe = mock.MagicMock()
    resources.CATALOGUE[kind].action("delete").perform(probe, "an-id")
    return probe.mock_calls[0][0]


def fetch_call(kind):
    probe = mock.MagicMock()
    resources.CATALOGUE[kind].fetch(probe, "an-id")
    return probe.mock_calls[0][0]


@pytest.fixture
def any_cloud(client):
    with client.session_transaction() as session:
        session[auth.CLOUD] = LOGGED_IN
    connection = mock.MagicMock()
    connection.session.get_user_id.return_value = "a-user"
    connection.session.auth.get_access.return_value.project_name = "admin"
    thing = mock.MagicMock(is_public=True)
    thing.id, thing.name = "an-id", "a-thing"
    thing.to_dict.return_value = {"id": "an-id", "name": "a-thing"}
    for kind in resources.CATALOGUE:
        operator.attrgetter(fetch_call(kind))(connection).return_value = thing
        operator.attrgetter(delete_call(kind))(connection).return_value = None
    with mock.patch("stratus.auth.connection", return_value=connection):
        yield connection


@pytest.mark.parametrize("kind", DELETABLE)
class TestEveryKindDeletesAlike:
    """`openstack <kind> delete` exists for all of these, and so does this."""

    def test_it_asks_first(self, client, any_cloud, kind):
        response = client.post(url("delete", kind=kind, item="an-id"))
        assert response.status_code == 200
        assert "cannot be undone" in response.get_data(as_text=True)
        operator.attrgetter(delete_call(kind))(any_cloud).assert_not_called()

    def test_the_question_names_the_thing(self, client, any_cloud, kind):
        page = client.post(url("delete", kind=kind, item="an-id")).get_data(
            as_text=True
        )
        assert "a-thing" in page

    def test_answering_deletes_it(self, client, any_cloud, kind):
        client.post(
            url("delete", kind=kind, item="an-id"), data={"confirmed": "delete"}
        )
        # The fetched resource, not its id.
        fetched = operator.attrgetter(fetch_call(kind))(any_cloud).return_value
        operator.attrgetter(delete_call(kind))(any_cloud).assert_called_once_with(
            fetched
        )

    def test_afterwards_you_land_on_the_listing(self, client, any_cloud, kind):
        response = client.post(
            url("delete", kind=kind, item="an-id"), data={"confirmed": "delete"}
        )
        assert response.headers["Location"] == f"/projects/{PROJECT}/{kind}"

    def test_the_button_is_on_the_page(self, client, any_cloud, kind):
        page = client.get(f"/projects/{PROJECT}/{kind}/an-id").get_data(as_text=True)
        assert f"/{kind}/an-id/delete" in page

    def test_it_needs_a_token_like_everything_else(self, client, any_cloud, kind):
        response = client.post(
            url("delete", kind=kind, item="an-id"),
            data={"confirmed": "delete"},
            csrf_token=False,
        )
        assert response.status_code == 400
        operator.attrgetter(delete_call(kind))(any_cloud).assert_not_called()


class TestAnActionThatAsksForSomething:
    """`openstack image import --method web-download --uri`."""

    IMAGE = "/projects/" + PROJECT + "/images/an-id"

    @pytest.fixture
    def glance(self, client, cloud):
        found = mock.MagicMock()
        found.id, found.name = "an-id", "cirros"
        found.to_dict.return_value = {"id": "an-id", "name": "cirros"}
        cloud.image.get_image.return_value = found
        return cloud

    def test_it_asks_for_the_url_first(self, client, glance):
        response = client.post(f"{self.IMAGE}/import")
        assert response.status_code == 200
        assert 'name="uri"' in response.get_data(as_text=True)
        glance.image.import_image.assert_not_called()

    def test_a_missing_url_comes_back_to_the_form(self, client, glance):
        response = client.post(f"{self.IMAGE}/import", data={"filled": "import"})
        assert "URL is needed" in response.get_data(as_text=True)
        glance.image.import_image.assert_not_called()

    def test_the_url_reaches_glance(self, client, glance):
        client.post(
            f"{self.IMAGE}/import",
            data={"filled": "import", "uri": "https://example.com/cirros.img"},
        )
        glance.image.import_image.assert_called_once_with(
            glance.image.get_image.return_value,
            method="web-download",
            uri="https://example.com/cirros.img",
        )

    def test_no_file_passes_through_this_application(self, client, glance):
        """Glance fetches the data. Nothing is uploaded here."""
        entries = [e.name for e in resources.CATALOGUE["images"].action("import").form]
        assert entries == ["uri"]

    def test_it_needs_a_token_like_any_other_action(self, client, glance):
        response = client.post(
            f"{self.IMAGE}/import",
            data={"filled": "import", "uri": "https://example.com/x.img"},
            csrf_token=False,
        )
        assert response.status_code == 400
        glance.image.import_image.assert_not_called()

    def test_afterwards_you_land_back_on_the_image(self, client, glance):
        response = client.post(
            f"{self.IMAGE}/import",
            data={"filled": "import", "uri": "https://example.com/x.img"},
        )
        assert response.headers["Location"] == self.IMAGE


class TestRefusalsWithoutAStatus:
    """The SDK rejects some requests before sending them."""

    @pytest.fixture
    def glance(self, client, cloud):
        found = mock.MagicMock()
        found.id, found.name = "an-id", "cirros"
        found.to_dict.return_value = {"id": "an-id", "name": "cirros"}
        cloud.image.get_image.return_value = found
        return cloud

    def test_an_import_the_sdk_rejects_is_reported_not_raised(
        self, client, glance
    ):
        """An image with no disk or container format cannot be imported."""
        glance.image.import_image.side_effect = openstack.exceptions.InvalidRequest(
            "Both container_format and disk_format are required"
        )
        response = client.post(
            f"/projects/{PROJECT}/images/an-id/import",
            data={"filled": "import", "uri": "https://example.com/x.img"},
            follow_redirects=True,
        )
        assert response.status_code == 200
        page = response.get_data(as_text=True)
        assert "was refused" in page
        assert "disk_format are required" in page

    def test_a_genuine_sdk_bug_is_still_a_500(self, client, glance, app):
        app.config["PROPAGATE_EXCEPTIONS"] = False
        glance.image.import_image.side_effect = openstack.exceptions.SDKException(
            "something else entirely"
        )
        response = client.post(
            f"/projects/{PROJECT}/images/an-id/import",
            data={"filled": "import", "uri": "https://example.com/x.img"},
        )
        assert response.status_code == 500


class TestAnActionThatAsksAndConfirms:
    """No action declares both today. The combination must still work."""

    def both(self):
        servers = resources.CATALOGUE["servers"]
        asking = servers.action("delete")._replace(
            form=(resources.Entry("why", "Reason", required=True),),
        )
        return servers._replace(actions=(asking,))

    def test_it_asks_then_confirms_then_acts(self, client, cloud):
        with mock.patch.dict(resources.CATALOGUE, {"servers": self.both()}):
            first = client.post(url("delete"))
            assert 'name="why"' in first.get_data(as_text=True)

            second = client.post(
                url("delete"), data={"filled": "delete", "why": "spring clean"}
            )
            page = second.get_data(as_text=True)
            assert "cannot be undone" in page
            # The answer travels through the question.
            assert 'name="why"' in page and 'value="spring clean"' in page
            cloud.compute.delete_server.assert_not_called()

            client.post(
                url("delete"),
                data={"filled": "delete", "why": "spring clean",
                      "confirmed": "delete"},
            )
            cloud.compute.delete_server.assert_called_once()


class TestATokenThatIsNotAscii:
    def test_it_is_turned_away_rather_than_crashing(self, client, cloud):
        """compare_digest refuses two str unless both are ASCII."""
        response = client.post(
            url("stop"), data={csrf.FIELD: "é"}, csrf_token=False
        )
        assert response.status_code == 400
        cloud.compute.stop_server.assert_not_called()

    def test_nothing_is_logged_as_a_bug(self, client, cloud, caplog):
        import logging

        with caplog.at_level(logging.WARNING):
            client.post(url("stop"), data={csrf.FIELD: "é"}, csrf_token=False)
        assert "unhandled failure" not in caplog.text
