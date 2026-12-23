"""gemini_key_slots lists the same slots as gemini_api_keys, without touching the key values."""

import itertools

from app.core.config import Settings

VALUES = ["", "  ", "key-a", " key-b "]
BASE = {
    "DB_HOST": "localhost",
    "DB_PORT": "5432",
    "DB_USERNAME": "u",
    "DB_PASSWORD": "p",
    "DB_DATABASE": "d",
    "REDIS_HOST": "localhost",
    "REDIS_PORT": "6379",
}


def test_slots_match_the_key_list_for_every_combination() -> None:
    for k1, k2, k3, k4, single in itertools.product(VALUES, VALUES, VALUES, VALUES, ["", "solo"]):
        env = {**BASE, "GEMINI_API_KEY_1": k1, "GEMINI_API_KEY_2": k2, "GEMINI_API_KEY_3": k3, "GEMINI_API_KEY_4": k4}
        env["GEMINI_API_KEY"] = single
        settings = Settings(env_file="/nonexistent", environ=env)
        pairs = settings.gemini_api_keys
        assert settings.gemini_key_slots == [slot for slot, _ in pairs]
        assert [settings.gemini_key_for_slot(slot) for slot in settings.gemini_key_slots] == [key for _, key in pairs]
