"""Render a resource as the rows of a listing or the pairs of a show page.

Nothing here is specific to a kind of resource. It handles the difference
between the CLI's label for a field and the openstacksdk attribute name,
and converts values for display. What each kind prints is declared in
resources.py.
"""

import typing

class Column(typing.NamedTuple):
    """One field, labelled as the CLI labels it.

    ``source`` is an openstacksdk attribute name, or a function of the
    resource for a column the CLI computes rather than reads.
    """

    label: str
    source: typing.Any

    def of(self, resource):
        if callable(self.source):
            return self.source(resource)
        return getattr(resource, self.source, None)

def rows_of(resources, columns, link=None):
    """Return one row per resource, for a listing.

    ``link`` maps a resource to the address its row points to. The first
    cell carries it, the first column being the identifier in every
    listing the CLI prints.
    """
    return [
        {
            "cells": [column.of(resource) for column in columns],
            "link": link(resource) if link else None,
        }
        for resource in resources
    ]

def readable(value, prefix=""):
    """Return a value formatted for display rather than as a Python repr.

    The CLI passes nested dictionaries and lists through its own
    formatting columns. Neither prints a raw ``{'disk': 0, 'ram': 0}``.
    """
    if value is None:
        return ""
    if isinstance(value, dict):
        # Every key is kept, including empty ones, because the CLI
        # prints those and an empty field differs from an absent one. A
        # nested dictionary flattens onto a dotted name, as the CLI
        # flattens it, so each entry contains one "=".
        parts = []
        for key, item in sorted(value.items()):
            name = f"{prefix}{key}"
            if isinstance(item, dict) and item:
                parts.append(readable(item, prefix=f"{name}."))
            else:
                parts.append(f"{name}={readable(item)}")
        return ", ".join(parts)
    if isinstance(value, (list, tuple, set, frozenset)):
        return ", ".join(str(readable(item)) for item in value)
    return value

def pairs_of(resource, columns):
    """Return (label, value) for each field of a show page.

    Values are passed through unaltered. ``openstack project show`` uses
    no formatting column, so an empty ``options`` prints as ``{}``.
    """
    return [(column.label, column.of(resource)) for column in columns]

# Bookkeeping openstacksdk hangs on every resource, which no API returns.
SDK_BOOKKEEPING = frozenset({"location"})


def fields_of(item, skips=frozenset(), optional=frozenset(), ignore_none=False):
    """Return a resource as a dict, under the openstacksdk attribute names.

    The CLI renames these before printing, so ``created_at`` prints as
    ``created`` and ``power_state`` as ``OS-EXT-STS:power_state``. Those
    names date from when the attributes were API extensions. The SDK names
    are kept here. Which fields appear follows the CLI.

    ``ignore_none`` omits attributes the service did not send. Glance
    requires it: the SDK image class declares every property an image may
    carry. Compute and neutron do not, because the nulls they send are
    values.
    """
    shown = {}
    for key, value in item.to_dict(ignore_none=ignore_none).items():
        if key in SDK_BOOKKEEPING or key in skips:
            continue
        if key in optional and value is None:
            continue
        shown[key] = value
    return shown

def rendered(shown, formatted=frozenset()):
    """Return sorted (label, value) pairs, formatting only named fields.

    The rest pass through, so None prints as None and an empty list as
    ``[]``, as the CLI prints a field it does not format.
    """
    return sorted(
        (key, readable(value) if key in formatted else value)
        for key, value in shown.items()
    )

def containers_in(shown):
    """Return the keys whose values are a list or a dict."""
    return {
        key
        for key, value in shown.items()
        if isinstance(value, (dict, list, tuple, set, frozenset))
    }