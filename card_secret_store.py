from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock


class CardSecretStoreError(RuntimeError):
    pass


class CardSecretSourceMissingError(CardSecretStoreError, FileNotFoundError):
    pass


class CardSecretOutOfStockError(CardSecretStoreError):
    pass


class CardSecretStore:
    def __init__(self, base_dir="data/card_secrets"):
        self.base_dir = Path(base_dir)
        self._lock = Lock()

    def get_item_file_path(self, item_id):
        normalized_item_id = str(item_id or "").strip()
        if not normalized_item_id:
            raise ValueError("item_id is required")
        return str(self.base_dir / f"{normalized_item_id}.txt")

    def reserve_next_secret(self, item_id):
        file_path = Path(self.get_item_file_path(item_id))

        with self._lock:
            if not file_path.exists():
                raise CardSecretSourceMissingError(f"card secret source missing: {file_path}")

            raw_text = file_path.read_text(encoding="utf-8")
            lines = raw_text.splitlines()
            next_secret = None
            remaining = []

            for line in lines:
                stripped = line.strip()
                if next_secret is None and stripped:
                    next_secret = stripped
                    continue
                if stripped:
                    remaining.append(stripped)

            if not next_secret:
                raise CardSecretOutOfStockError(f"card secret source empty: {file_path}")

            file_path.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(
                "w",
                encoding="utf-8",
                dir=str(file_path.parent),
                delete=False,
                newline="\n",
            ) as temp_file:
                if remaining:
                    temp_file.write("\n".join(remaining) + "\n")
                temp_name = temp_file.name

            Path(temp_name).replace(file_path)
            return next_secret
