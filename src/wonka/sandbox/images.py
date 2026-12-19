"""Pulling the images Wonka runs in again, so a floating tag gets upstream fixes.

Podman keeps using the copy of a tag it pulled first, so `wonka clean` pulls
every tag of each configured or shipped image's repository found here.
"""

from __future__ import annotations

from collections.abc import Iterable

from wonka.output import print_warning
from wonka.sandbox.podman import SandboxError, local_images, pull


def repository(image: str) -> str:
    """Return an image's name without its tag or digest."""
    name = image.split("@", 1)[0]
    head, slash, last = name.rpartition("/")
    return f"{head}{slash}{last.split(':', 1)[0]}"


def _matches(listed: str, wanted: str) -> bool:
    """Whether a local repository is a wanted one, named with or without a registry."""
    return listed == wanted or listed.endswith(f"/{wanted}")


def refresh(images: Iterable[str]) -> int:
    """Pull each local image whose repository is one of `images`', at every tag.

    `images` may hold `{version}`, which only their tag has. A pull, or the
    listing, that fails is printed and skipped. Returns how many were pulled.
    """
    wanted = {repository(image) for image in images}
    try:
        names = sorted(set(local_images()))
    except SandboxError as error:
        print_warning(f"Could not list the local images to pull: {error}")
        return 0
    pulled = 0
    for name in names:
        if not any(_matches(repository(name), other) for other in wanted):
            continue
        try:
            print(pull(name))
        except ValueError as error:
            print_warning(str(error))
            continue
        except OSError as error:
            print_warning(f"Could not pull {name}: {error}")
            continue
        pulled += 1
    return pulled
