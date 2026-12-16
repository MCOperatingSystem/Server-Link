# SPDX-License-Identifier: GPL-3.0-or-later
"""Every Server Link version works with every other one (the user's rule, Dec 16, from
v0.0.9 on). Earlier releases' source (from the git tags) run next to this one: an old admin
with a new member and a new admin with an old member. They join, take each other's signed
plans (with fields the old one doesn't know), chat on MCOS Messenger both ways, and an old
admin makes a new computer an admin too, whose changes it then takes.

Rules that keep this true (also in README "Compatibility"): never rename or remove a field
of the plan, /net/state or a channel's header; old machines ignore what they don't know;
a new feature's default for a plan without its field must be what old versions do, or be
written into the plan by the new admin once so that everyone agrees."""

import os
import re
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_network import ROOT, TMP, Machine, wait  # noqa: E402
from test_phone import JAR, Phone  # noqa: E402

SINCE = (0, 0, 9)  # the first version that all later ones must work with
EVERY = int(os.environ.get("SERVER_LINK_COMPAT_VERSIONS", "3"))  # newest N, plus SINCE


def old_versions():
    try:
        out = subprocess.run(["git", "-C", ROOT, "tag", "--list", "v*"], capture_output=True, text=True,
                             timeout=30).stdout.split()
    except OSError:
        return []
    tags = sorted((tuple(map(int, m.groups())), t) for t in out if (m := re.fullmatch(r"v(\d+)\.(\d+)\.(\d+)", t)))
    tags = [(v, t) for v, t in tags if v >= SINCE]
    pick = tags[-EVERY:] + [x for x in tags if x[0] == SINCE]
    return sorted({t for _, t in pick})


def unpack(tag):
    dest = os.path.join(TMP, "old-" + tag)
    if not os.path.exists(dest):
        os.makedirs(dest)
        arc = subprocess.run(["git", "-C", ROOT, "archive", tag, "src"], capture_output=True, timeout=60, check=True)
        subprocess.run(["tar", "-x", "-C", dest], input=arc.stdout, check=True, timeout=60)
    return os.path.join(dest, "src")


def old_phone_jar(tag):
    """The phone's core of that release, built with gradle (only when asked: it takes a while)."""
    if not os.environ.get("SERVER_LINK_COMPAT_PHONE") or not shutil.which("gradle"):
        return None
    dest = os.path.join(TMP, "old-phone-" + tag)
    jar = os.path.join(dest, "android", "core", "build", "libs", "core-all.jar")
    if not os.path.exists(jar):
        os.makedirs(dest, exist_ok=True)
        arc = subprocess.run(["git", "-C", ROOT, "archive", tag, "android"], capture_output=True, timeout=60, check=True)
        subprocess.run(["tar", "-x", "-C", dest], input=arc.stdout, check=True, timeout=60)
        subprocess.run(["gradle", "-p", os.path.join(dest, "android"), "-PcoreOnly", ":core:fatJar", "-q"],
                       check=True, timeout=900, capture_output=True)
    return jar


LAST = {}


def send_ok(machine, cid, text):
    out = LAST[machine.name] = machine.py("from server_link.node import channels\n"
                     f"try:\n    channels.send_text({cid!r}, {text!r})\n    print('sent')\n"
                     "except Exception as e:\n    print('no', e)")
    return out.strip() == "sent"


def got(machine, text):
    return text in machine.py("import json\nfrom server_link.node import channels\n"
                              "print(json.dumps([m.get('text') for m in channels.messages()]))")


def contact_text(machine, other):
    return machine.state("__import__('server_link.node.messenger', fromlist=['x']).contacts()")[other.device]["text"]


@unittest.skipUnless(shutil.which("git") and old_versions(), "no earlier release tags here")
class CompatTest(unittest.TestCase):
    def pair(self, admin, member, tag):
        code = admin.cli("create", "Home " + tag).stdout.rsplit(" ", 1)[1].strip()
        member.cli("join", code, "--host", f"127.0.0.1:{admin.port}")
        admin.see(member)
        member.see(admin)
        wait(lambda: member.device in admin.state("state.network()['plan']['members']"), timeout=30)
        admin.py("from server_link.node import messenger; messenger.set_for_network(True)")
        wait(lambda: member.device in admin.state(
            "__import__('server_link.node.messenger', fromlist=['x']).contacts()"), timeout=40)
        wait(lambda: admin.device in member.state(
            "__import__('server_link.node.messenger', fromlist=['x']).contacts()"), timeout=40)
        a2m, m2a = contact_text(admin, member), contact_text(member, admin)
        for sender, cid, receiver, text in ((admin, a2m, member, f"hi from the admin {tag}"),
                                            (member, m2a, admin, f"hi back {tag}")):
            try:
                wait(lambda: send_ok(sender, cid, text), timeout=60)
                wait(lambda: got(receiver, text), timeout=30)
            except AssertionError:
                setup = receiver.state("state.setup_state()['setup']")
                raise AssertionError(f"{sender.name} -> {receiver.name}: {LAST.get(sender.name)!r}; "
                                     f"{receiver.name}'s setup: {setup}") from None

    def test_versions(self):
        for tag in old_versions():
            with self.subTest(old=tag):
                old_src = unpack(tag)
                n = tag.replace(".", "")
                # a new admin, an old member
                new_admin, old_member = Machine(f"c-new-admin-{n}"), Machine(f"c-old-member-{n}", src=old_src)
                try:
                    self.pair(new_admin, old_member, tag)
                    new_admin.py("from server_link.node import admin; admin.rename_network('Renamed by new')")
                    wait(lambda: old_member.state("state.network()['plan']['network']['name']") == "Renamed by new",
                         timeout=30)
                finally:
                    new_admin.stop()
                    old_member.stop()
                # an old admin, a new member, then the new one made an admin too
                old_admin, new_member = Machine(f"c-old-admin-{n}", src=old_src), Machine(f"c-new-member-{n}")
                try:
                    self.pair(old_admin, new_member, tag)
                    old_admin.cli("admin", "add", new_member.name.title())
                    wait(lambda: new_member.state("state.has_code()"), timeout=40)
                    new_member.py("from server_link.node import admin; admin.rename_network('Renamed by new admin')")
                    wait(lambda: old_admin.state("state.network()['plan']['network']['name']") ==
                         "Renamed by new admin", timeout=30)
                    old_admin.py("from server_link.node import admin; admin.rename_network('Back to old')")
                    wait(lambda: new_member.state("state.network()['plan']['network']['name']") == "Back to old",
                         timeout=30)
                    # Messenger still works both ways after both admins changed the plan
                    a2m = contact_text(old_admin, new_member)
                    wait(lambda: send_ok(old_admin, a2m, f"still here {tag}"), timeout=40)
                    wait(lambda: got(new_member, f"still here {tag}"), timeout=30)
                finally:
                    old_admin.stop()
                    new_member.stop()
                # phones: an old phone with a new admin, and a new phone with an old admin
                jar = old_phone_jar(tag)
                if jar and os.path.exists(JAR):
                    self.phones(tag, n, old_src, jar)

    def phones(self, tag, n, old_src, old_jar):
        for admin_src, jar, who in ((None, old_jar, "old-phone"), (old_src, JAR, "new-phone")):
            m = Machine(f"c-{who}-admin-{n}", **({"src": admin_src} if admin_src else {}))
            phone = Phone(f"{who}-{n}", jar=jar)
            try:
                code = m.cli("create", "Phones " + tag).stdout.rsplit(" ", 1)[1].strip()
                m.py("from server_link.node import messenger; messenger.set_for_network(True)")
                self.assertIn("joined", phone.join(code, m))
                phone.run()
                phone.do(f"found {m.device} 127.0.0.1 {m.port}")
                wait(lambda: m.device in phone.do("status")["contacts"], timeout=40)
                cid = phone.do("status")["contacts"][m.device]["text"]
                wait(lambda: phone.do(f"send {cid} phone says hi", want="how").get("how") == "sent", timeout=40)
                wait(lambda: got(m, "phone says hi"), timeout=30)
            finally:
                phone.stop()
                m.stop()


if __name__ == "__main__":
    unittest.main()
