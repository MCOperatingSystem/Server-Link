# SPDX-License-Identifier: GPL-3.0-or-later
"""More than one admin: the network's creator makes another machine an admin; that admin
gets the network's keys and code by itself, changes the network, and everyone takes it.
Only the creator chooses admins; taking admin away makes a new code and the old admin's
changes aren't taken any more. Two admins changing at the same moment end up the same
everywhere. A non-creator admin can leave the network."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_network import Machine, wait  # noqa: E402


class AdminsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.me = Machine("a-me")
        cls.sister = Machine("a-sister")
        cls.dad = Machine("a-dad")
        cls.all = [cls.me, cls.sister, cls.dad]
        for m in cls.all:
            m.see(*[o for o in cls.all if o is not m])
        for m in cls.all:
            m.ready()

    @classmethod
    def tearDownClass(cls):
        for m in cls.all:
            m.stop()

    def plan(self, m):
        return m.state("state.network()['plan']")

    def test_admins(self):
        me, sister, dad = self.me, self.sister, self.dad
        code = me.cli("create", "Home").stdout.rsplit(" ", 1)[1].strip()
        sister.cli("join", code, "--host", f"127.0.0.1:{me.port}")
        dad.cli("join", code, "--host", f"127.0.0.1:{me.port}")
        wait(lambda: all(len([x for x in self.plan(m)["members"].values() if not x.get("spare")]) == 3 for m in self.all), timeout=30)

        # every member's key ends up in the plan
        wait(lambda: all(m.get("key") for m in self.plan(dad)["members"].values() if not m.get("spare")), timeout=30)

        # only the creator makes admins
        r = sister.cli("admin", "add", "A-Dad", ok=False)
        self.assertIn("admins", r.stderr)
        me.cli("admin", "add", "A-Sister")
        wait(lambda: sister.state("state.is_admin()") and sister.state("state.has_code()"), timeout=30)
        self.assertEqual(sister.cli("code").stdout.strip(), me.cli("code").stdout.strip())
        r = sister.cli("admin", "add", "A-Dad", ok=False)
        self.assertIn("Only the computer that made the network", r.stderr)
        r = sister.py("from server_link.node import admin\ntry:\n    admin.delete_network()\n"
                      "except admin.AdminError as e:\n    print(e)")
        self.assertIn("Only the computer that made the network", r)

        # her change reaches everyone
        cid = sister.cli("channel", "text", "A-Sister", "A-Dad", "name=Chores").stdout.strip()
        wait(lambda: cid in self.plan(dad)["channels"] and cid in self.plan(me)["channels"])

        # dad (not an admin) can't sneak in a plan signed with his own key
        r = dad.py("import json\nfrom server_link import crypto\nfrom server_link.node import state, peers\n"
                   "net = state.network(); p = json.loads(json.dumps(net['plan']))\n"
                   "p['version'] += 5; p['network']['name'] = 'Hacked'\n"
                   "me = state.identity()['device']\n"
                   "p['signer'] = {'device': me}\n"
                   "p['signer']['sig'] = crypto.sign(crypto.load_key(state.identity()['key']), dict(p, signer={'device': me}))\n"
                   f"print(peers.call({me.device!r}, 'POST', '/net/plan', {{'plan': p, 'signature': 'x'}}))")
        self.assertIn("False", r)

        # someone joins with the code through her
        new_code = sister.cli("code").stdout.strip()
        self.assertTrue(new_code)

        # two admins change the network at the same moment: everyone ends up with the same plan
        me.cli("channel", "files", "A-Me", "A-Dad", "name=From me")
        sister.cli("channel", "files", "A-Sister", "A-Me", "name=From her")

        def same():
            sigs = {m.state("state.network()['signature']") for m in self.all}
            return len(sigs) == 1
        wait(same, timeout=40)
        # (one right after the other: hers was made on top of mine, so both are there)
        names = {c.get("name") for c in self.plan(dad)["channels"].values()}
        self.assertTrue({"From me", "From her"} <= names, names)

        # taking admin away: a new code, her keys go, her later plans aren't taken
        kept_key = sister.state("state.network()['ca_key']")
        # (a change she makes while away, with many more versions than the creator's)
        away = sister.py("import json\nfrom server_link.node import state\nstate.save_network = lambda net: None\n"
                         "net = state.network(); p = json.loads(json.dumps(net['plan']))\n"
                         "p['version'] += 20; p['network']['name'] = 'While away'\n"
                         "net = state.sign_plan(net, p)\n"
                         "print(json.dumps({'plan': net['plan'], 'signature': net['signature']}))")
        old = me.cli("code").stdout.strip()
        me.cli("admin", "remove", "A-Sister")
        wait(lambda: not sister.state("state.is_admin()") and not sister.state("'ca_key' in state.network()"),
             timeout=30)
        # she comes back with it: nobody takes it, and she takes the creator's plan instead
        r = sister.py("import json\nfrom server_link.node import peers\n"
                      f"d = json.loads({away!r})\n"
                      f"print(peers.call({me.device!r}, 'POST', '/net/plan', d))\n"
                      f"print(peers.call({dad.device!r}, 'POST', '/net/plan', d))")
        self.assertNotIn("True", r)
        sister.py("import json\nfrom server_link.node import state\n"
                  f"d = json.loads({away!r}); net = state.network()\n"
                  "net['plan'], net['signature'] = d['plan'], d['signature']; state.save_network(net)")
        wait(lambda: self.plan(sister)["network"]["name"] == "Home", timeout=40)
        self.assertEqual(self.plan(dad)["network"]["name"], "Home")
        self.assertNotEqual(me.cli("code").stdout.strip(), old)
        r = sister.cli("channel", "text", "A-Sister", "A-Me", ok=False)
        self.assertIn("admins", r.stderr)
        # even with the network key she copied before: not taken
        r = sister.py("import json\nfrom server_link.node import state, peers\n"
                      f"net = state.network(); net['ca_key'] = {kept_key!r}\n"
                      "p = json.loads(json.dumps(net['plan'])); p['network']['name'] = 'Hacked'\n"
                      "net = state.sign_plan(net, p)\n"
                      f"print(peers.call({me.device!r}, 'POST', '/net/plan', {{'plan': net['plan'], 'signature': net['signature']}}))")
        self.assertIn("False", r)
        self.assertEqual(self.plan(me)["network"]["name"], "Home")

        # an admin (not the creator) leaves by themselves
        me.cli("admin", "add", "A-Dad")
        wait(lambda: dad.state("state.has_code()"), timeout=30)
        dad.cli("leave")
        self.assertTrue(dad.state("state.network() is None"))
        wait(lambda: dad.device not in self.plan(me)["members"])
        status = me.cli("status").stdout
        self.assertIn("made the network", status)


if __name__ == "__main__":
    unittest.main()
