"""Safely migrate shop logins and create the initial admin account."""

import os
import hashlib
import secrets
from pathlib import Path

import mysql.connector
from dotenv import load_dotenv

ADMIN_PASSWORD_ITERATIONS = 600_000


def make_admin_hash(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, ADMIN_PASSWORD_ITERATIONS)
    return f"pbkdf2_sha256${ADMIN_PASSWORD_ITERATIONS}${salt.hex()}${digest.hex()}"


def main() -> int:
    api_env = Path(__file__).resolve().parents[1] / "project" / "api" / "config.env"
    load_dotenv(dotenv_path=api_env)

    connection_values = {
        "host": os.getenv("DB_HOST"),
        "user": os.getenv("DB_USER"),
        "password": os.getenv("DB_PASSWORD"),
        "database": os.getenv("DB_NAME"),
    }
    if not all(connection_values.values()):
        print("Не удалось запустить миграцию: проверьте DB_HOST, DB_USER, DB_PASSWORD и DB_NAME в project/api/config.env.")
        return 1

    try:
        connection = mysql.connector.connect(**connection_values)
    except mysql.connector.Error as error:
        print(f"Не удалось подключиться к MySQL или выполнить миграцию (код {error.errno}).")
        return 1
    try:
        cursor = connection.cursor()
        cursor.execute("""
            SELECT COUNT(*)
            FROM INFORMATION_SCHEMA.COLUMNS
            WHERE TABLE_SCHEMA = DATABASE()
              AND TABLE_NAME = 'shop'
              AND COLUMN_NAME = 'login'
        """)
        has_login_column = cursor.fetchone()[0] > 0

        if not has_login_column:
            cursor.execute(
                "ALTER TABLE shop ADD COLUMN login VARCHAR(100) NOT NULL DEFAULT 'login' AFTER name"
            )
            print("Колонка shop.login добавлена. Для существующих точек установлен логин login.")
        else:
            cursor.execute("""
                UPDATE shop SET login = 'login'
                WHERE login IS NULL OR TRIM(login) = ''
            """)
            print(f"Колонка shop.login уже есть. Пустых логинов обновлено: {cursor.rowcount}.")

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS admins (
                id INT UNSIGNED NOT NULL AUTO_INCREMENT,
                login VARCHAR(100) NOT NULL,
                password_hash VARCHAR(255) NOT NULL,
                is_active TINYINT(1) NOT NULL DEFAULT 1,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (id),
                UNIQUE KEY uq_admins_login (login)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)
        cursor.execute("SELECT id FROM admins WHERE login = %s LIMIT 1", ("admin",))
        if cursor.fetchone() is None:
            cursor.execute(
                "INSERT INTO admins (login, password_hash) VALUES (%s, %s)",
                ("admin", make_admin_hash("1111"))
            )
            print("Создан начальный администратор admin; пароль сохранён как PBKDF2-хэш.")
        else:
            print("Таблица admins уже содержит admin; существующий пароль оставлен без изменений.")

        connection.commit()
        cursor.close()
        return 0
    finally:
        connection.close()


if __name__ == "__main__":
    raise SystemExit(main())
