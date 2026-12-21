"""Security group rules, which the CLI prints unlike anything else.

Two of the columns are computed rather than read, and creating a rule
fills in three values neutron would otherwise leave unset. Both are
checked here against what ``openstack security group rule`` does.
"""

import unittest.mock as mock

import pytest

from stratus import auth, resources

from .conftest import FakeResource

PROJECT = "54766a28ae56492591852dc1b53e9b66"
RULES = f"/projects/{PROJECT}/security-group-rules"
LOGGED_IN = {
    "auth_url": "https://keystone.test/v3",
    "username": "admin",
    "user_domain_name": "Default",
    "token": "a-token",
}
KIND = resources.CATALOGUE["security-group-rules"]


def a_rule(**over):
    """A rule carrying what neutron sends, before any formatting."""
    fields = {
        "id": "rule-1",
        "protocol": "tcp",
        "ether_type": "IPv4",
        "remote_ip_prefix": None,
        "port_range_min": None,
        "port_range_max": None,
        "direction": "ingress",
        "remote_group_id": None,
        "remote_address_group_id": None,
        "security_group_id": "group-1",
        "name": None,
        "tags": [],
        "description": "",
    }
    fields.update(over)
    return FakeResource(**fields)


class TestPortRange:
    """``22:24`` for a port range, ``type=3:code=0`` for ICMP."""

    @pytest.mark.parametrize(
        "rule, shown",
        [
            (a_rule(port_range_min=22, port_range_max=22), "22:22"),
            (a_rule(port_range_min=22, port_range_max=24), "22:24"),
            (a_rule(port_range_min=80, port_range_max=None), "80:80"),
            (a_rule(port_range_min=None, port_range_max=443), "443:443"),
            (a_rule(), ""),
        ],
    )
    def test_a_port_range(self, rule, shown):
        assert resources.port_range(rule) == shown

    @pytest.mark.parametrize(
        "protocol", ["icmp", "icmpv6", "ipv6-icmp", "1", "58"]
    )
    def test_icmp_reuses_the_fields_for_type_and_code(self, protocol):
        rule = a_rule(protocol=protocol, port_range_min=3, port_range_max=0)
        # The code is zero, which the CLI leaves out: it prints a code
        # only where one is set, and treats zero as unset.
        assert resources.port_range(rule) == "type=3"

    def test_icmp_with_a_type_and_a_code(self):
        rule = a_rule(protocol="icmp", port_range_min=3, port_range_max=1)
        assert resources.port_range(rule) == "type=3:code=1"

    def test_icmp_with_neither(self):
        assert resources.port_range(a_rule(protocol="icmp")) == ""


class TestIpRange:
    """An unset prefix means every address, and the CLI says which."""

    def test_a_prefix_is_shown_as_it_stands(self):
        rule = a_rule(remote_ip_prefix="10.0.0.0/24")
        assert resources.ip_range(rule) == "10.0.0.0/24"

    def test_nothing_set_on_an_ipv4_rule(self):
        assert resources.ip_range(a_rule()) == "0.0.0.0/0"

    def test_nothing_set_on_an_ipv6_rule(self):
        assert resources.ip_range(a_rule(ether_type="IPv6")) == "::/0"

    def test_an_ethertype_neutron_did_not_send(self):
        assert resources.ip_range(a_rule(ether_type=None)) == ""


class TestTheColumns:
    def test_the_group_is_a_column_when_the_listing_spans_groups(self):
        headings = [c.label for c in KIND.columns_for({}, {})]
        assert headings[-1] == "Security Group"

    def test_and_not_when_one_group_was_asked_for(self):
        """The CLI drops it: every row would carry the same value."""
        narrowed = {"security_group_id": "group-1"}
        headings = [c.label for c in KIND.columns_for({}, narrowed)]
        assert "Security Group" not in headings

    def test_the_rest_follow_the_cli(self):
        headings = [c.label for c in KIND.columns_for({}, {})]
        assert headings == [
            "ID",
            "IP Protocol",
            "Ethertype",
            "IP Range",
            "Port Range",
            "Direction",
            "Remote Security Group",
            "Remote Address Group",
            "Security Group",
        ]


class TestCreating:
    """The three defaults the CLI applies before neutron sees the rule."""

    def made(self, **attrs):
        connection = mock.MagicMock()
        resources.security_group_rule(connection, **attrs)
        return connection.network.create_security_group_rule.call_args.kwargs

    def test_a_rule_is_ingress_unless_it_says_otherwise(self):
        assert self.made(security_group_id="g")["direction"] == "ingress"

    def test_egress_is_kept(self):
        assert self.made(direction="egress")["direction"] == "egress"

    def test_the_ethertype_follows_an_ordinary_protocol(self):
        assert self.made(protocol="tcp")["ether_type"] == "IPv4"

    @pytest.mark.parametrize(
        "protocol", ["ipv6-icmp", "ipv6-frag", "41", "58", "60"]
    )
    def test_the_ethertype_follows_an_ipv6_protocol(self, protocol):
        assert self.made(protocol=protocol)["ether_type"] == "IPv6"

    def test_a_chosen_ethertype_wins_over_the_protocol(self):
        sent = self.made(protocol="ipv6-icmp", ether_type="IPv4")
        assert sent["ether_type"] == "IPv4"

    def test_any_protocol_is_sent_as_no_protocol(self):
        """Neutron spells "every protocol" as an absent one."""
        assert self.made(protocol="any")["protocol"] is None

    def test_no_protocol_is_sent_as_no_protocol(self):
        assert self.made(security_group_id="g")["protocol"] is None

    def test_an_open_ipv4_rule_gets_the_prefix_that_says_so(self):
        assert self.made(protocol="tcp")["remote_ip_prefix"] == "0.0.0.0/0"

    def test_an_open_ipv6_rule_gets_the_other_one(self):
        assert self.made(protocol="ipv6-icmp")["remote_ip_prefix"] == "::/0"

    def test_a_given_prefix_is_left_alone(self):
        sent = self.made(remote_ip_prefix="10.0.0.0/24")
        assert sent["remote_ip_prefix"] == "10.0.0.0/24"

    def test_a_remote_group_is_not_overridden_with_a_prefix(self):
        """Neutron refuses a rule carrying both ends."""
        sent = self.made(remote_group_id="group-2")
        assert "remote_ip_prefix" not in sent


@pytest.fixture
def cloud(client):
    with client.session_transaction() as session:
        session[auth.CLOUD] = LOGGED_IN
    connection = mock.MagicMock()
    connection.session.get_user_id.return_value = "a-user"
    connection.session.auth.get_access.return_value.project_name = "admin"
    connection.network.security_group_rules.return_value = [
        a_rule(protocol="tcp", port_range_min=22, port_range_max=22)
    ]
    connection.network.get_security_group_rule.return_value = a_rule()
    with mock.patch("stratus.auth.connection", return_value=connection):
        yield connection


class TestThePages:
    def test_the_listing_shows_the_computed_columns(self, client, cloud):
        page = client.get(RULES).get_data(as_text=True)
        assert "22:22" in page
        assert "0.0.0.0/0" in page

    def test_a_group_may_be_asked_for(self, client, cloud):
        client.get(f"{RULES}?security_group_id=group-1")
        sent = cloud.network.security_group_rules.call_args.kwargs
        assert sent["security_group_id"] == "group-1"

    def test_the_show_page_leaves_out_what_a_rule_has_no_use_for(
        self, client, cloud
    ):
        """A rule carries no name and no tags, and the CLI hides both."""
        page = client.get(f"{RULES}/rule-1").get_data(as_text=True)
        assert "Tags" not in page
        assert "Name" not in page

    def test_a_rule_can_be_deleted(self, client, cloud):
        response = client.post(
            f"{RULES}/rule-1/delete", data={"confirmed": "delete"}
        )
        assert response.status_code == 302
        cloud.network.delete_security_group_rule.assert_called_once()

    def test_a_rule_cannot_be_updated(self):
        """There is no `security group rule set` to follow."""
        assert not KIND.updatable
