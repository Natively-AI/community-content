"""Move the images of .mdx files to Cloudflare and rewrite their links.

The .mdx files are written by contributors, so their paths and image URLs are
untrusted input. This script runs with CLOUDFLARE_API_TOKEN: never run it on a
pull request's checkout.
"""

import ipaddress
import os
import re
import socket
import sys
from pathlib import Path
from urllib.parse import urlsplit

import requests

CLOUDFLARE_DOMAIN = "imagedelivery.net"
UPLOAD_URL = "https://api.cloudflare.com/client/v4/accounts/df2eef4c5a85afb0880466202079da1b/images/v1"
VARIANT = "full"  # The specific variant name you want to use
MAX_IMAGE_BYTES = 10 * 1024 * 1024
TIMEOUT_SECONDS = 30
REPO_ROOT = Path(__file__).resolve().parent.parent
# Azure's host service: a public address that only answers inside a runner.
BLOCKED_ADDRESSES = {ipaddress.ip_address("168.63.129.16")}

_getaddrinfo = socket.getaddrinfo


def is_public_address(address):
    ip = ipaddress.ip_address(address)
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return ip.is_global and not ip.is_multicast and ip not in BLOCKED_ADDRESSES


def public_getaddrinfo(*args, **kwargs):
    """Resolve a host to its public addresses only.

    Every connection resolves its host here, redirects included, and connects to
    the address returned, so a host cannot pass a check and then change.
    """
    results = [r for r in _getaddrinfo(*args, **kwargs) if is_public_address(r[4][0])]
    if not results:
        raise socket.gaierror(socket.EAI_NONAME, "no public address")
    return results


socket.getaddrinfo = public_getaddrinfo


def host_of(url):
    """Return the host of an http(s) URL, or None for anything else."""
    try:
        parts = urlsplit(url)
        return parts.hostname if parts.scheme in ("http", "https") else None
    except ValueError:
        return None


def download_image(image_url):
    """Return the bytes at image_url, or None if they cannot be downloaded."""
    try:
        with requests.Session() as session:
            session.trust_env = False  # No proxy or .netrc from the environment
            with session.get(image_url, timeout=TIMEOUT_SECONDS, stream=True) as response:
                response.raise_for_status()
                image = bytearray()
                for chunk in response.iter_content(64 * 1024):
                    image += chunk
                    if len(image) > MAX_IMAGE_BYTES:
                        print(f"Error: image is larger than {MAX_IMAGE_BYTES} bytes: {image_url!r}")
                        return None
                return bytes(image)
    except (requests.exceptions.RequestException, ValueError) as e:
        print(f"Error downloading image {image_url!r}: {type(e).__name__}")
        return None


def upload_image(image_name, image, token):
    """
    Upload an image to Cloudflare and retrieve the URL of the specific image variant.

    :return: The URL of the full-size variant of the uploaded image or None if upload fails.
    """
    try:
        response = requests.post(
            UPLOAD_URL,
            headers={"Authorization": f"Bearer {token}"},
            files={"file": (image_name, image)},
            timeout=TIMEOUT_SECONDS,
            allow_redirects=False,
        )
        if response.status_code != 200:
            print(f"Error: Cloudflare answered {response.status_code}.")
            return None
        variants = (response.json().get("result") or {}).get("variants") or []
    except (requests.exceptions.RequestException, ValueError) as e:
        # Only the type: the message of a bad header error contains the token.
        print(f"Error uploading image: {type(e).__name__}")
        return None

    for variant in variants:
        if host_of(variant) == CLOUDFLARE_DOMAIN and variant.endswith(f"/{VARIANT}"):
            return variant
    print("Warning: No full-size variant found in the uploaded image response.")
    return None


def process_image_links(file_path, token):
    """
    Process image links in the given .mdx file. If any image URLs are found,
    they are downloaded, uploaded to Cloudflare, and replaced with the new URL.

    :return: True if changes were made to the file, False otherwise.
    """
    path = REPO_ROOT / file_path
    if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(REPO_ROOT):
        print(f"Skipping {file_path!r}: not a regular file in this repository.")
        return False

    print(f"Processing file: {file_path!r}")
    # newline="" keeps the file's own line endings.
    with open(path, encoding="utf-8", newline="") as file:
        content = file.read()

    # Regular expression to find all <Img> tags and extract the src attribute (image URLs)
    pattern = re.compile(r'<Img[^<>]*\ssrc="(.*?)"\s[^<>]*?/?>')
    changes_made = False

    for image_url in dict.fromkeys(pattern.findall(content)):
        host = host_of(image_url)
        # Skip images that are already hosted on Cloudflare
        if host is None or host == CLOUDFLARE_DOMAIN:
            print(f"Nothing to move: {image_url!r}")
            continue

        image = download_image(image_url)
        if not image:
            continue

        image_name = re.sub(r"[^A-Za-z0-9._-]", "_", os.path.basename(urlsplit(image_url).path))[-100:]
        new_image_url = upload_image(image_name or "image", image, token)
        if new_image_url:
            content = content.replace(f'src="{image_url}"', f'src="{new_image_url}"')
            print(f"Replaced {image_url!r} with {new_image_url!r}")
            changes_made = True

    if changes_made:
        with open(path, "w", encoding="utf-8", newline="") as file:
            file.write(content)

    return changes_made


def main():
    token = os.environ.get("CLOUDFLARE_API_TOKEN", "").strip()
    if not token:
        print("Error: CLOUDFLARE_API_TOKEN environment variable is not set.")
        return 1

    # Take the list of changed files as arguments from the command line
    files = [file_path for file_path in sys.argv[1:] if file_path.endswith(".mdx")]
    changed = [file_path for file_path in files if process_image_links(file_path, token)]
    print(f"Changed {len(changed)} of {len(files)} files.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
