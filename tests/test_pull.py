# SPDX-License-Identifier: GPL-3.0-or-later
"""One way only: this computer can't reach the other one (its firewall, its router, a wrong
address), but the other one reaches this computer. Messages and files still arrive: the
other one fetches them when it checks in."""

import json
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_network import Machine, wait  # noqa: E402

DEAD = 9  # (nothing answers there)


class PullTest(unittest.TestCase):
    def test_one_way(self):
        me, sis = Machine("pme"), Machine("psis")
        try:
            me.see(sis)
            sis.see(me)
            time.sleep(1)
            code = me.cli("create", "Home").stdout.rsplit(" ", 1)[1].strip()
            sis.cli("join", code, "--host", f"127.0.0.1:{me.port}")
            me.py("from server_link.node import messenger; messenger.set_for_network(True)")
            q = "import json\nfrom server_link.node import messenger, state, channels\nprint(json.dumps({}))"
            look = lambda m, e: json.loads(m.py(q.format(e)))  # noqa: E731
            for m in (me, sis):
                wait(lambda m=m: len(look(m, "messenger.contacts()")) == 1 and
                     all("files" in c for c in look(m, "messenger.contacts()").values()), 40)
                wait(lambda m=m: "messenger" in look(m, "state.setup_state()['setup']['nodes']"), 20)
            # from now on this computer only knows a dead address for sis (and sis tells it
            # the same dead one), but sis still reaches this computer
            info = os.path.join(sis.env["XDG_STATE_HOME"], "server-link", "service.json")
            with open(info) as f:
                svc = json.load(f)
            svc["port"] = DEAD
            with open(info, "w") as f:
                json.dump(svc, f)
            me.stop()  # (forgets the address that worked)
            found = os.path.join(me.env["XDG_STATE_HOME"], "server-link", "found.json")
            with open(found) as f:
                known = json.load(f)
            known[sis.device].update(addresses=["127.0.0.1"], port=DEAD)
            with open(found, "w") as f:
                json.dump(known, f)
            me.start()
            time.sleep(2)
            to = look(me, "messenger.contacts()")[sis.device]
            how = me.py(f"from server_link.node import messenger; print(messenger.send_text({to['text']!r}, 'one way'))")
            self.assertEqual(how.strip(), "waiting")
            path = os.path.join(me.home, "shot.png")
            with open(path, "wb") as f:
                f.write(os.urandom(3_000_000))
            how = me.py(f"from server_link.node import messenger; print(messenger.send_files({to['files']!r}, [{path!r}]))")
            self.assertEqual(how.strip(), "waiting")
            waiting = "[m for m in channels.messages() if m.get('waiting')]"
            self.assertTrue(all(m.get("why") for m in look(me, waiting)))  # (says why under it)
            inbox = "[m['text'] for m in channels.messages()]"
            wait(lambda: "one way" in look(sis, inbox), 60)
            got = os.path.join(sis.home, "Server Link", "Received", "Pme", "shot.png")
            wait(lambda: os.path.exists(got) and os.path.getsize(got) == 3_000_000, 60)
            wait(lambda: look(me, waiting) == [] and not look(me, "messenger.outbox()"), 30)
        finally:
            me.stop()
            sis.stop()


from test_phone import JAR, Phone  # noqa: E402


@unittest.skipUnless(os.path.exists(JAR) and __import__("shutil").which("java"), "the phone's core isn't built")
class PhonePullTest(unittest.TestCase):
    def test_phone_one_way(self):
        """The phone can't reach the computer (its firewall), the computer reaches the phone."""
        me, phone = Machine("pp-me"), Phone("Pullphone")
        try:
            time.sleep(1)
            code = me.cli("create", "Home").stdout.rsplit(" ", 1)[1].strip()
            self.assertEqual(phone.join(code, me).get("joined"), "Home")
            phone.run()
            phone.do(f"found {me.device} 127.0.0.1 {me.port}")
            me.py("from server_link.node import messenger; messenger.set_for_network(True)")
            wait(lambda: len(phone.do("status")["contacts"]) == 1, 40)
            # the computer knows where the phone is (it told it); now the phone loses the computer
            wait(lambda: phone.device in json.loads(open(os.path.join(
                me.env["XDG_STATE_HOME"], "server-link", "found.json")).read()), 20)
            info = os.path.join(me.env["XDG_STATE_HOME"], "server-link", "service.json")
            with open(info) as f:
                svc = json.load(f)
            svc["port"] = DEAD  # (and the computer tells it the same dead port)
            with open(info, "w") as f:
                json.dump(svc, f)
            phone.do(f"found {me.device} 127.0.0.1 {DEAD}")
            phone.stop()
            phone.run()
            cid = phone.do("status")["contacts"][me.device]["text"]
            r = phone.do(f"send {cid} through the back door")
            # ("sent" when the computer happened to look in the moment the phone waits for that)
            self.assertIn(r.get("how"), ("waiting", "sent"), r)
            with open(os.path.join(phone.dir, "found.json")) as f:
                self.assertEqual(json.load(f)[me.device]["port"], DEAD)  # (so it didn't go the direct way)
            inbox = "import json\nfrom server_link.node import channels\nprint(json.dumps([m['text'] for m in channels.messages()]))"
            wait(lambda: "through the back door" in json.loads(me.py(inbox)), 60)
        finally:
            phone.stop()
            me.stop()


@unittest.skipUnless(os.path.exists(JAR) and __import__("shutil").which("java"), "the phone's core isn't built")
class PcToPhonePullTest(unittest.TestCase):
    def test_pc_to_phone_one_way(self):
        """The computer can't reach the phone (a firewall drops what goes to its port), the phone
        reaches the computer: what the computer sends still arrives (needs root and iptables)."""
        import shutil
        import subprocess
        if os.geteuid() != 0 or not shutil.which("iptables"):
            self.skipTest("needs root and iptables")
        me, phone = Machine("pt-me"), Phone("Pcphone")
        rule = None
        try:
            time.sleep(1)
            code = me.cli("create", "Home").stdout.rsplit(" ", 1)[1].strip()
            self.assertEqual(phone.join(code, me).get("joined"), "Home")
            phone.run()
            phone.do(f"found {me.device} 127.0.0.1 {me.port}")
            me.py("from server_link.node import messenger; messenger.set_for_network(True)")
            wait(lambda: len(phone.do("status")["contacts"]) == 1, 40)
            rule = ["INPUT", "-p", "tcp", "--dport", str(phone.port), "--syn", "-j", "DROP"]
            if subprocess.run(["iptables", "-I", *rule], capture_output=True).returncode:
                rule = None
                self.skipTest("iptables can't add rules here")
            me.stop()
            me.start()  # (forgets the connection that worked)
            time.sleep(2)
            theirs = json.loads(me.py("import json\nfrom server_link.node import messenger\n"
                                      "print(json.dumps(messenger.contacts()))"))
            cid = theirs[phone.device]["text"]
            how = me.py(f"from server_link.node import messenger; print(messenger.send_text({cid!r}, 'pc to phone'))")
            self.assertEqual(how.strip(), "waiting")
            ev = phone.next(lambda e: e.get("event") == "message" and not e["message"]["sent"], 60)
            self.assertEqual(ev["message"]["text"], "pc to phone")
        finally:
            if rule:
                subprocess.run(["iptables", "-D", *rule])
            phone.stop()
            me.stop()
