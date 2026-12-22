import os, sys, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "agent"))
os.environ.setdefault("TWINAX_QEMU_ROOT", "/nonexistent-twinax-qemu")   # never the real twinax QEMU a member agent installed here
import cpumask, mover, launcher

BASE = "fpu sse sse2 pni ssse3 sse4_1 sse4_2 avx avx2 aes hwp vmx rapl".split()
D = BASE + ["pcid", "smx"]                       # i7-1360P: two more flags than the server's i3-1215U
HP = list(BASE)


class Mask(unittest.TestCase):
    def test_mask_only_what_another_lacks(self):
        self.assertEqual(cpumask.mask_for("GenuineIntel", D, [{"cpu_vendor": "GenuineIntel", "cpu_flags": HP}]), ["pcid", "smx"])
        self.assertEqual(cpumask.mask_for("GenuineIntel", HP, [{"cpu_vendor": "GenuineIntel", "cpu_flags": D}]), [])

    def test_other_maker_ignored(self):
        self.assertEqual(cpumask.mask_for("GenuineIntel", D, [{"cpu_vendor": "AuthenticAMD", "cpu_flags": ["fpu"]}]), [])

    def test_host_only_bookkeeping_never_in_mask(self):
        self.assertEqual(cpumask.mask_for("GenuineIntel", HP + ["rapl", "hwp"], [{"cpu_vendor": "GenuineIntel", "cpu_flags": HP[:-1] + ["vmx"]}]),
                         [])                                                # rapl/hwp/vmx never reach a guest: nothing to mask

    def test_a_much_older_cpu_is_left_out_not_masked_for(self):
        new = HP + ["sha_ni", "vaes", "gfni", "clflushopt"]                         # 4 extras: more than MAX_MASK
        self.assertEqual(cpumask.mask_for("GenuineIntel", new, [{"cpu_vendor": "GenuineIntel", "cpu_flags": HP}]), [])
        self.assertFalse(cpumask.ok_for(new, [], HP))                                # so moves with it are warm/quick

    def test_a_small_node_without_avx_never_shrinks_the_mask(self):
        n4020 = [f for f in BASE if f not in ("avx", "avx2")] + ["sha_ni"]          # Celeron N4020 / Pentium N5000: no AVX (option a)
        self.assertEqual(cpumask.mask_for("GenuineIntel", D, [{"cpu_vendor": "GenuineIntel", "cpu_flags": HP},
                                                              {"cpu_vendor": "GenuineIntel", "cpu_flags": n4020}]), ["pcid", "smx"])
        mask = cpumask.mask_for("GenuineIntel", D, [{"cpu_vendor": "GenuineIntel", "cpu_flags": n4020}])
        self.assertFalse(cpumask.ok_for(D, mask, n4020))                            # so a move to it is warm/quick, never live
        self.assertEqual(cpumask.mask_for("GenuineIntel", n4020, [{"cpu_vendor": "GenuineIntel", "cpu_flags": D}]), ["sha-ni"])   # it masks for the big ones

    def test_ht_is_topology_not_a_mask(self):
        # 2-vCPU VM members report no ht; QEMU sets HTT from -smp anyway (measured), so it must never mask or block a move
        self.assertEqual(cpumask.mask_for("GenuineIntel", D + ["ht"], [{"cpu_vendor": "GenuineIntel", "cpu_flags": HP}]), ["pcid", "smx"])
        self.assertTrue(cpumask.ok_for(HP + ["ht"], [], HP))

    def test_apply_masks_only_host(self):
        self.assertEqual(launcher.mask_cpu(["-cpu", "host", "-x"], ["pcid", "smx"]), ["-cpu", "host,-pcid,-smx", "-x"])
        self.assertEqual(launcher.mask_cpu(["-cpu", "host,migratable=on"], ["pcid"]), ["-cpu", "host,migratable=on,-pcid"])
        self.assertEqual(launcher.mask_cpu(["-cpu", "qemu64"], ["pcid"]), ["-cpu", "qemu64"])
        self.assertEqual(launcher.mask_cpu(["-cpu", "host"], ["bad flag;rm"]), ["-cpu", "host"])
        self.assertEqual(cpumask.apply(["-cpu", "host"], ["pcid"]), launcher.mask_cpu(["-cpu", "host"], ["pcid"]))

    def test_live_decision_with_mask(self):
        def end(flags, v="GenuineIntel"):
            return {"master": False, "agent": "0.7.19", "caps": {"arch": "x86_64", "cpu_vendor": v, "cpu_flags": flags, "qemu_version": "10.2.4",
                                                                   "qemu_machines": ["pc-i440fx-8.2"]}}
        dev = {"type": "qemu", "qemu": {"options": "-cpu host"}}
        self.assertEqual(mover.decide(end(D), end(HP), dev, "pc-i440fx-8.2")[0], "warm")                      # started without a mask
        self.assertEqual(mover.decide(end(D), end(HP), dev, "pc-i440fx-8.2", ["pcid", "smx"])[0], "live")      # started with it
        self.assertEqual(mover.decide(end(HP), end(D), dev, "pc-i440fx-8.2")[0], "live")
        self.assertEqual(mover.decide(end(D, "AuthenticAMD"), end(HP), dev, "pc-i440fx-8.2", ["pcid", "smx"])[0], "warm")


class CarrySafety(unittest.TestCase):
    """Found live: config typed while the device still booted landed in exec mode (every line became a DNS lookup)."""
    def test_ready_needs_a_settled_prompt(self):
        import carry
        seq = iter(["S1#", "TWINAXMOVE#"])                    # the hostname changes between two looks: still loading its startup config
        self.assertFalse(carry.ready(lambda send=None, wait=1, wake=None: next(seq)))
        self.assertTrue(carry.ready(lambda send=None, wait=1, wake=None: "TWINAXMOVE#"))
        self.assertFalse(carry.ready(lambda send=None, wait=1, wake=None: "Translating \"end\"...domain server"))

    def test_apply_refuses_outside_config_mode(self):
        import carry
        typed = []
        def io(send=None, wait=1, wake=None):
            typed.append(send)
            return f"{send}\nS1>"                             # `configure terminal` is not accepted in this mode
        with self.assertRaises(carry.ReadFail):
            carry.apply(io, "ios", "hostname X\ninterface Loopback1\n")
        self.assertEqual([t for t in typed if t is not None], ["configure terminal"])   # only reads after it: nothing else was typed


if __name__ == "__main__":
    unittest.main()
