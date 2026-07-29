"""
Central configuration, loaded from environment variables / .env file.
"""
import os
from dotenv import load_dotenv

load_dotenv()


class Settings:
    # --- PostgreSQL ---
    DB_HOST: str = os.getenv("DB_HOST", "localhost")
    DB_PORT: str = os.getenv("DB_PORT", "5432")
    DB_NAME: str = os.getenv("DB_NAME", "motor_test_bench")
    DB_USER: str = os.getenv("DB_USER", "postgres")
    DB_PASSWORD: str = os.getenv("DB_PASSWORD", "postgres")

    @property
    def DATABASE_URL(self) -> str:
        # Allow a full override via DATABASE_URL if the user prefers that.
        override = os.getenv("DATABASE_URL")
        if override:
            return override
        return (
            f"postgresql+psycopg2://{self.DB_USER}:{self.DB_PASSWORD}"
            f"@{self.DB_HOST}:{self.DB_PORT}/{self.DB_NAME}"
        )

    # --- Serial link to the ESP32 test bench ---
    SERIAL_PORT: str = os.getenv("SERIAL_PORT", "COM3")  # e.g. "COM5" on Windows, "/dev/ttyUSB0" on Linux
    SERIAL_BAUD: int = int(os.getenv("SERIAL_BAUD", "115200"))

    # If no ESP32 is plugged in (or SIMULATE=true), we generate realistic
    # fake telemetry so the UI/backend can be tested end-to-end without hardware.
    SIMULATE: bool = os.getenv("SIMULATE", "true").lower() == "true"

    # --- Misc ---
    CORS_ORIGINS: list = ["*"]  # tighten this in production


settings = Settings()
