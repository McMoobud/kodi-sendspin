"""1.1.0 review fixes: crypto backends, delay validation.

    python3 -m unittest tests.test_release_fixes -v
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "service.sendspin", "resources", "lib"))

from sendspin import crypto  # noqa: E402

RFC7748_A = bytes.fromhex("77076d0a7318a57d3c16c17251b26645df4c2f87ebc0992ab177fba51db92c2a")
RFC7748_B = bytes.fromhex("5dab087e624a8a4b79e17f8b83800ee66f3bb1292618b6fd1c2f8b27ff88e0eb")
RFC7748_K = "4a5d9d5ba4ce2de1728e3bf480350f25e07e21c947d19e3376f09b3c1e161742"


def _have(mod):
    try:
        __import__(mod)
        return True
    except ImportError:
        return False


class X25519Test(unittest.TestCase):
    def test_module_api_matches_rfc7748(self):  # native or pure, whichever is active
        shared = crypto.x25519(RFC7748_A, crypto.x25519_public(RFC7748_B))
        self.assertEqual(shared.hex(), RFC7748_K)

    def test_native_and_pure_agree(self):
        if crypto._NATIVE_X25519 is None:
            self.skipTest("cryptography not installed")
        self.assertEqual(crypto.x25519_public(RFC7748_A), crypto._x25519_pure(RFC7748_A, crypto._BASE))

    def test_low_order_key_rejected(self):
        with self.assertRaises(crypto.CryptoError):
            crypto.x25519(RFC7748_A, bytes(32))


@unittest.skipUnless(_have("Cryptodome") or _have("Crypto"), "pycryptodome not installed")
class CryptodomeBackendTest(unittest.TestCase):
    def test_self_test_and_interop_with_pure(self):
        cls = crypto._self_test(crypto._cryptodome_backend())
        key, nonce = bytes(range(32)), bytes(12)
        ct = cls(key).encrypt(nonce, b"pcm", b"ad")
        self.assertEqual(crypto._PureChaChaPoly(key).decrypt(nonce, ct, b"ad"), b"pcm")
        with self.assertRaises(crypto.CryptoError):
            cls(key).decrypt(nonce, ct[:-1] + bytes([ct[-1] ^ 1]), b"ad")


class DelayCommandTest(unittest.TestCase):
    def _client(self):
        from sendspin import client as client_mod
        c = client_mod.SendspinClient.__new__(client_mod.SendspinClient)
        c.pipeline = type("P", (), {"static_delay_us": 0})()
        c.seen, c.sent = [], []
        c.listener = type("L", (), {"on_static_delay": lambda _s, d: c.seen.append(d)})()
        c.send_state = lambda: c.sent.append(True)
        return c

    def test_non_numeric_delay_is_ignored(self):
        c = self._client()
        c._on_command({"command": "set_static_delay", "static_delay_ms": "abc"})
        self.assertEqual((c.pipeline.static_delay_us, c.seen), (0, []))

    def test_delay_is_clamped(self):
        c = self._client()
        c._on_command({"command": "set_output_delay", "output_delay_ms": 99999})
        self.assertEqual(c.seen, [5000])


if __name__ == "__main__":
    unittest.main()
