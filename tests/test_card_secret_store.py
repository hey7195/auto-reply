import os
import tempfile
import unittest

from card_secret_store import CardSecretOutOfStockError, CardSecretSourceMissingError, CardSecretStore


class CardSecretStoreTests(unittest.TestCase):
    def test_reserve_next_secret_removes_first_non_empty_line(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            item_file = os.path.join(temp_dir, "1030517415693.txt")
            with open(item_file, "w", encoding="utf-8") as fh:
                fh.write("code-1\n\ncode-2\n")

            store = CardSecretStore(base_dir=temp_dir)

            secret = store.reserve_next_secret("1030517415693")

            self.assertEqual(secret, "code-1")
            with open(item_file, "r", encoding="utf-8") as fh:
                self.assertEqual(fh.read(), "code-2\n")

    def test_reserve_next_secret_raises_missing_source_for_unknown_item(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = CardSecretStore(base_dir=temp_dir)

            with self.assertRaises(CardSecretSourceMissingError):
                store.reserve_next_secret("1030517415693")

    def test_reserve_next_secret_raises_out_of_stock_when_file_has_no_usable_lines(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            item_file = os.path.join(temp_dir, "1030517415693.txt")
            with open(item_file, "w", encoding="utf-8") as fh:
                fh.write("\n \n")

            store = CardSecretStore(base_dir=temp_dir)

            with self.assertRaises(CardSecretOutOfStockError):
                store.reserve_next_secret("1030517415693")


if __name__ == "__main__":
    unittest.main()
