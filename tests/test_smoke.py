import unittest


class SmokeTest(unittest.TestCase):
    def test_package_imports(self):
        import traffic  # noqa: F401


if __name__ == "__main__":
    unittest.main()
