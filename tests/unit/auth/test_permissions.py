from goosebit.auth import check_permissions
from goosebit.auth.permissions import GOOSEBIT_PERMISSIONS


def test_single_permission() -> None:
    assert check_permissions([GOOSEBIT_PERMISSIONS["device"]["read"]()], ["goosebit.device.read"])


def test_wildcard_sub_permission() -> None:
    assert check_permissions([GOOSEBIT_PERMISSIONS["device"]["read"]()], ["goosebit.device.*"])


def test_root_permission() -> None:
    assert check_permissions([GOOSEBIT_PERMISSIONS["device"]["read"]()], ["goosebit.device"])


def test_root_wildcard_permission() -> None:
    assert check_permissions([GOOSEBIT_PERMISSIONS["device"]["read"]()], ["*"])


def test_multiple_single_permissions() -> None:
    assert check_permissions(
        [GOOSEBIT_PERMISSIONS["device"]["read"](), GOOSEBIT_PERMISSIONS["device"]["write"]()],
        ["goosebit.device.read", "goosebit.device.write"],
    )


def test_invalid_multiple_single_permissions() -> None:
    assert not check_permissions(
        [GOOSEBIT_PERMISSIONS["device"]["read"](), GOOSEBIT_PERMISSIONS["device"]["write"]()],
        ["goosebit.device.read", "goosebit.device.read"],
    )


def test_multiple_root_wildcard_permissions() -> None:
    assert check_permissions(
        [
            GOOSEBIT_PERMISSIONS["device"]["write"](),
            GOOSEBIT_PERMISSIONS["device"]["read"](),
            GOOSEBIT_PERMISSIONS["software"]["read"](),
        ],
        ["goosebit.*.read", "goosebit.device.write"],
    )


def test_more_specific_permission_does_not_grant_parent_scope() -> None:
    # previously raised IndexError
    assert not check_permissions([GOOSEBIT_PERMISSIONS["device"]()], ["goosebit.device.read"])


def test_more_specific_permission_does_not_grant_root_scope() -> None:
    assert not check_permissions(["goosebit"], ["goosebit.device.read"])


def test_can_grant_own_permissions() -> None:
    from goosebit.auth import can_grant_permissions

    assert can_grant_permissions(["*"], ["*"])
    assert can_grant_permissions(["goosebit"], ["goosebit.device.read", "!goosebit.settings"])
    assert not can_grant_permissions(["goosebit"], ["*"])
    assert not can_grant_permissions(["goosebit.device.read"], ["goosebit.device"])


def test_can_grant_respects_granter_denials() -> None:
    from goosebit.auth import can_grant_permissions

    granter = ["*", "!goosebit.settings"]
    assert not can_grant_permissions(granter, ["goosebit"])
    assert not can_grant_permissions(granter, ["goosebit.settings.users.write"])
    assert can_grant_permissions(granter, ["goosebit", "!goosebit.settings"])
    assert can_grant_permissions(granter, ["goosebit.device"])


def test_can_grant_intermediate_wildcard_respects_overlapping_denials() -> None:
    from goosebit.auth import can_grant_permissions

    grant = "goosebit.*.read"
    granter = ["goosebit", "!goosebit.device"]
    assert not can_grant_permissions(granter, [grant])
    assert can_grant_permissions(granter, [grant, "!goosebit.device"])
    assert can_grant_permissions(["goosebit", "!goosebit.device.write"], [grant])
