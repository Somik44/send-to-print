import os
import uuid
import logging
import aiofiles
import traceback
import json
import asyncio
import websockets
import aiomysql
import jwt
import hashlib
import hmac
import secrets
import zipfile
import re
from pathlib import Path
from datetime import datetime, timedelta, timezone
from fastapi import FastAPI, HTTPException, UploadFile, Form, File, Query, WebSocket, Depends, Header, Request
from fastapi.responses import JSONResponse, FileResponse, RedirectResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from pydantic import BaseModel
from typing import Optional, List
from decimal import Decimal
from fastapi.middleware.cors import CORSMiddleware
from starlette.websockets import WebSocketDisconnect
from json import JSONDecodeError
from starlette.websockets import WebSocketState, WebSocketDisconnect
import aiohttp
from dotenv import load_dotenv
from cryptography.fernet import Fernet
from yookassa import Configuration, Payment
from slowapi import Limiter
from slowapi.util import get_remote_address
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
from contextlib import asynccontextmanager
import time

LOGGING_CONFIG = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "default": {
            "()": "uvicorn.logging.DefaultFormatter",
            "fmt": "%(asctime)s - %(levelname)s - %(message)s",
            "datefmt": "%Y-%m-%d %H:%M:%S",
            "use_colors": False,
        },
        "access": {
            "()": "uvicorn.logging.AccessFormatter",
            "fmt": '%(asctime)s - %(levelname)s - %(client_addr)s - "%(request_line)s" %(status_code)s',
            "datefmt": "%Y-%m-%d %H:%M:%S",
            "use_colors": False,
        },
    },
    "handlers": {
        "default": {
            "formatter": "default",
            "class": "logging.handlers.RotatingFileHandler",
            "filename": "api.log",
            "maxBytes": 5 * 1024 * 1024,  # 5 MB
            "backupCount": 5,
            "encoding": "utf8",
        },
        "access": {
            "formatter": "access",
            "class": "logging.handlers.RotatingFileHandler",
            "filename": "api.log",
            "maxBytes": 5 * 1024 * 1024,  # 5 MB
            "backupCount": 5,
            "encoding": "utf8",
        },
    },
    "loggers": {
        "uvicorn": {"handlers": ["default"], "level": "INFO", "propagate": False},
        "uvicorn.error": {"level": "INFO", "propagate": False},
        "uvicorn.access": {"handlers": ["access"], "level": "INFO", "propagate": False},
    },
}
 
# TELEGRAM_BOT_URL = "https://t.me/print_there_bot"
TELEGRAM_BOT_URL = "tg://resolve?domain=print_there_bot"
VK_BOT_URL = "https://vk.ru/im?sel=-236864741"
MAX_BOT_URL = "https://max.ru/id526220392706_bot"
env_path = os.path.join(os.path.dirname(__file__), 'config.env')
load_dotenv(dotenv_path=env_path)

MASTER_KEY = os.getenv("MASTER_KEY")
if not MASTER_KEY:
    raise ValueError("MASTER_KEY not set")

cipher = Fernet(MASTER_KEY.encode())

ADMIN_API_KEY = os.getenv("ADMIN_API_KEY")
if not ADMIN_API_KEY:
    raise ValueError("ADMIN_API_KEY is not set in the environment file!")
INTERNAL_API_KEY = os.getenv("INTERNAL_API_KEY")
if not INTERNAL_API_KEY:
    raise ValueError("INTERNAL_API_KEY is not set in the environment file!")

JWT_SECRET = os.getenv("JWT_SECRET")
JWT_ALGORITHM = os.getenv("JWT_ALGORITHM")
ACCESS_TOKEN_EXPIRE_HOURS = int(os.getenv("ACCESS_TOKEN_EXPIRE_HOURS"))
API_URL = os.getenv("API_URL")
security = HTTPBearer()
admin_security = HTTPBearer(auto_error=False)


class TokenData(BaseModel):
    shop_id: int
    exp: datetime


# Изменение в POST /shops
class ShopCreate(BaseModel):
    name: str
    address: str
    w_hours: str
    price_bw: float
    price_cl: float
    login: str = "login"
    password: str
    franchise_id: int


# Новые модели
class ShopUpdate(BaseModel):
        name: Optional[str] = None
        address: Optional[str] = None
        w_hours: Optional[str] = None
        price_bw: Optional[float] = None
        price_cl: Optional[float] = None
        login: Optional[str] = None
        password: Optional[str] = None
        franchise_id: Optional[int] = None
        is_active: Optional[int] = None


class FranchiseOut(BaseModel):
    id: int
    name: str


class OrderUpdate(BaseModel):
    status: Optional[str] = None


class FranchiseCreate(BaseModel):
    name: str
    yk_shop_id: str
    yk_secret_key: str


class PaymentCreateRequest(BaseModel):
    order_id: int


class AdminLoginRequest(BaseModel):
    login: str
    password: str


class AdminCreateRequest(BaseModel):
    login: str
    password: str


class LogExportRequest(BaseModel):
    sources: List[str]


def rate_limit_key(request: Request):
    if request.headers.get("x-api-key") == INTERNAL_API_KEY:
        return "internal"
    return get_remote_address(request)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await migrate_shop_login_column()
    await migrate_admins_table()
    cleanup_expired_log_exports()
    task = asyncio.create_task(clean_orphaned_files())
    log_export_cleanup_task = asyncio.create_task(clean_log_exports_periodically())
    yield
    task.cancel()
    log_export_cleanup_task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    try:
        await log_export_cleanup_task
    except asyncio.CancelledError:
        pass

app = FastAPI(lifespan=lifespan)
limiter = Limiter(key_func=rate_limit_key)

app.state.limiter = limiter
app.add_middleware(SlowAPIMiddleware)

UPLOAD_FOLDER = os.path.abspath('uploads')
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
LOG_EXPORT_DIR = Path(os.path.abspath(os.getenv("LOG_EXPORT_DIR", os.path.join(os.getcwd(), "log_exports"))))
LOG_EXPORT_DIR.mkdir(parents=True, exist_ok=True)
LOG_EXPORT_RETENTION = timedelta(days=3)
ADMIN_PASSWORD_ITERATIONS = 600_000
TELEGRAM_FILE_URL_SECRET = re.compile(rb"https?://api\.telegram\.org/file/bot[^\s/\"']+")

PROJECT_ROOT = Path(__file__).resolve().parents[2]
LOG_SOURCES = {
    "api": {"name": "API", "filename": "api.log", "dirs": [Path.cwd(), Path(__file__).resolve().parent, PROJECT_ROOT]},
    "telegram": {"name": "Telegram бот", "filename": "bot.log", "dirs": [Path.cwd(), PROJECT_ROOT / "project" / "bot", PROJECT_ROOT]},
    "vk": {"name": "VK бот", "filename": "vk_bot.log", "dirs": [Path.cwd(), PROJECT_ROOT / "project" / "bot", PROJECT_ROOT]},
    "max": {"name": "MAX бот", "filename": "max_bot.log", "dirs": [Path.cwd(), PROJECT_ROOT / "project" / "bot", PROJECT_ROOT]},
    "desktop": {"name": "Десктопное приложение", "filename": "desktop_app.log", "dirs": [Path.cwd(), PROJECT_ROOT / "project" / "desktop", PROJECT_ROOT]},
}


async def notify_bot(order_id: int, status: str):
    """Отправляет уведомление об изменении статуса заказа в соответствующий канал (Telegram или VK)."""
    try:
        # Получаем данные заказа вместе с платформой
        async with await get_db() as conn:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                await cursor.execute("""
                    SELECT o.user_id, o.ID, s.address, o.con_code, o.platform
                    FROM `order` o
                    JOIN shop s ON o.ID_shop = s.ID_shop
                    WHERE o.ID = %s
                """, (order_id,))
                data = await cursor.fetchone()

        if not data:
            logging.warning(f"Order {order_id} not found for notification")
            return

        platform = data.get('platform', 'telegram')  # по умолчанию telegram

        if platform == 'telegram':
            # Отправка уведомления Telegram боту через WebSocket
            try:
                async with websockets.connect("ws://localhost:8001") as ws:
                    payload = {
                        "type": "status_update",
                        "status": status,
                        "user_id": data['user_id'],
                        "order_id": data['ID'],
                        "address": data['address'],
                        "con_code": data['con_code']
                    }
                    await ws.send(json.dumps(payload))
                    logging.info(f"Sent status '{status}' for order {order_id} to Telegram user {data['user_id']}")
            except ConnectionRefusedError:
                logging.error(f"Telegram WebSocket connection refused to ws://localhost:8001")
            except Exception as e:
                logging.error(f"Telegram WebSocket notification error: {e}")

        elif platform == 'vk':
            # Отправка уведомления VK боту через HTTP POST
            try:
                async with aiohttp.ClientSession() as session:
                    await session.post(
                        "http://localhost:8002/notify",
                        json={
                            "order_id": data['ID'],
                            "status": status,
                            "user_id": data['user_id'],
                            "address": data['address'],
                            "con_code": data['con_code']
                        },
                        headers={"X-Internal-Key": INTERNAL_API_KEY}
                    )
                    logging.info(f"Sent status '{status}' for order {order_id} to VK user {data['user_id']}")
            except Exception as e:
                logging.error(f"VK HTTP notification error: {e}")
        elif platform == 'max':
            # Отправка уведомления MAX боту через HTTP POST (как в VK)
            try:
                async with aiohttp.ClientSession() as session:
                    await session.post(
                        "http://localhost:8004/notify",
                        json={
                            "order_id": data['ID'],
                            "status": status,
                            "user_id": data['user_id'],
                            "address": data['address'],
                            "con_code": data['con_code']
                        },
                        headers={"X-Internal-Key": INTERNAL_API_KEY}
                    )
                    logging.info(f"Sent status '{status}' for order {order_id} to MAX user {data['user_id']}")
            except Exception as e:
                logging.error(f"MAX HTTP notification error: {e}")
        else:
            logging.warning(f"Unknown platform {platform} for order {order_id}")
    except Exception as e:
        logging.error(f"Error in notify_bot: {traceback.format_exc()}")


# Database configuration
async def get_db():
    return await aiomysql.connect(
        host=os.getenv("DB_HOST"),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD"),
        db=os.getenv("DB_NAME"),
        autocommit=False,
        cursorclass=aiomysql.DictCursor
    )


async def migrate_shop_login_column():
    """Adds a default login to existing shop accounts without dropping data."""
    conn = await get_db()
    try:
        async with conn.cursor(aiomysql.DictCursor) as cursor:
            await cursor.execute("""
                SELECT COUNT(*) AS column_exists
                FROM INFORMATION_SCHEMA.COLUMNS
                WHERE TABLE_SCHEMA = DATABASE()
                  AND TABLE_NAME = 'shop'
                  AND COLUMN_NAME = 'login'
            """)
            row = await cursor.fetchone()
            if not row or not row["column_exists"]:
                await cursor.execute(
                    "ALTER TABLE shop ADD COLUMN login VARCHAR(100) NOT NULL DEFAULT 'login' AFTER name"
                )
                logging.info("Added shop.login; existing shops use the default login")
            else:
                await cursor.execute("""
                    UPDATE shop SET login = 'login'
                    WHERE login IS NULL OR TRIM(login) = ''
                """)
                logging.info("Filled missing shop logins with the default login")
        await conn.commit()
    finally:
        conn.close()


def hash_admin_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    derived = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, ADMIN_PASSWORD_ITERATIONS)
    return f"pbkdf2_sha256${ADMIN_PASSWORD_ITERATIONS}${salt.hex()}${derived.hex()}"


def verify_admin_password(password: str, stored_hash: str) -> bool:
    try:
        algorithm, iterations, salt_hex, digest_hex = stored_hash.split("$", 3)
        if algorithm != "pbkdf2_sha256":
            return False
        derived = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(iterations)
        ).hex()
        return hmac.compare_digest(derived, digest_hex)
    except (ValueError, TypeError):
        return False


async def migrate_admins_table():
    """Create the admin account table and seed the requested initial account once."""
    conn = await get_db()
    try:
        async with conn.cursor() as cursor:
            await cursor.execute("""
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
            await cursor.execute("SELECT id FROM admins WHERE login = %s LIMIT 1", ("admin",))
            existing_admin = await cursor.fetchone()
            if not existing_admin:
                await cursor.execute(
                    "INSERT INTO admins (login, password_hash) VALUES (%s, %s)",
                    ("admin", hash_admin_password("1111"))
                )
                logging.info("Created initial admin account")
        await conn.commit()
    finally:
        conn.close()


# Helper functions
def decimal_to_float(obj):
    if isinstance(obj, Decimal):
        return float(obj)
    raise TypeError


def encrypt_value(value: str) -> str:
    return cipher.encrypt(value.encode()).decode()


def decrypt_value(value: str) -> str:
    return cipher.decrypt(value.encode()).decode()


async def verify_admin_key(
    x_admin_key: str = Header(None),
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(admin_security),
):
    """Поддерживает старый API-key и JWT-сеанс новой веб-админки."""
    if x_admin_key and hmac.compare_digest(x_admin_key, ADMIN_API_KEY):
        return
    if credentials and credentials.scheme.lower() == "bearer":
        try:
            payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
            if payload.get("role") == "admin" and payload.get("type") == "admin":
                return
        except jwt.InvalidTokenError:
            pass
    raise HTTPException(status_code=401, detail="Admin authentication required")


async def get_franchise_credentials(franchise_id: int):
    async with await get_db() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cursor:
            await cursor.execute("""
                SELECT yk_shop_id, yk_secret_key
                FROM franchise
                WHERE id = %s AND is_active = 1
            """, (franchise_id,))

            data = await cursor.fetchone()

            if not data:
                raise HTTPException(404, detail="Franchise not found or inactive")

            try:
                decrypted_secret = decrypt_value(data['yk_secret_key'])
            except Exception:
                logging.error("Failed to decrypt YooKassa secret key")
                raise HTTPException(500, detail="Decryption error")

            return {
                "shop_id": data['yk_shop_id'],
                "secret_key": decrypted_secret
            }


async def get_franchise_id_by_shop(shop_id: int) -> int:
    async with await get_db() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cursor:
            await cursor.execute("""
                SELECT franchise_id
                FROM shop
                WHERE ID_shop = %s AND is_active = 1
            """, (shop_id,))

            data = await cursor.fetchone()

            if not data or not data['franchise_id']:
                raise HTTPException(404, detail="Shop has no franchise assigned")

            return data['franchise_id']


async def delete_order_file(order_id: int, file_path: str) -> bool:
    """Удаляет файл заказа с диска, если он существует."""
    try:
        full_path = os.path.join(UPLOAD_FOLDER, file_path)
        if os.path.exists(full_path):
            os.remove(full_path)
            logging.info(f"Deleted file for order {order_id}: {file_path}")
            return True
        else:
            logging.warning(f"File for order {order_id} not found: {file_path}")
            return False
    except Exception as e:
        logging.error(f"Error deleting file for order {order_id}: {e}")
        return False


async def clean_orphaned_files():
    """Периодически удаляет файлы отменённых/завершённых заказов и старые временные файлы."""
    while True:
        try:
            # 1. Удаляем файлы отменённых и завершённых заказов
            async with await get_db() as conn:
                async with conn.cursor(aiomysql.DictCursor) as cursor:
                    await cursor.execute("""
                        SELECT ID, file_path
                        FROM `order`
                        WHERE status IN ('canceled', 'completed')
                          AND file_path IS NOT NULL
                          AND file_path != ''
                    """)
                    orders = await cursor.fetchall()
                    for order in orders:
                        file_path = order['file_path']
                        full_path = os.path.join(UPLOAD_FOLDER, file_path)
                        if os.path.exists(full_path):
                            try:
                                os.remove(full_path)
                                logging.info(f"Cleaned orphaned order file: {file_path} for order {order['ID']}")
                            except Exception as e:
                                logging.error(f"Failed to clean order file {file_path}: {e}")

            # 2. Удаляем старые временные файлы (temp_*), старше 1 часа
            now = time.time()
            for filename in os.listdir(UPLOAD_FOLDER):
                if filename.startswith("temp_"):
                    file_path = os.path.join(UPLOAD_FOLDER, filename)
                    if os.path.isfile(file_path):
                        file_age = now - os.path.getmtime(file_path)
                        if file_age > 3600:  # 1 час
                            try:
                                os.remove(file_path)
                                logging.info(f"Deleted old temp file: {filename}")
                            except Exception as e:
                                logging.error(f"Failed to delete old temp file {filename}: {e}")
        except Exception as e:
            logging.error(f"Error in clean_orphaned_files: {e}", exc_info=True)

        await asyncio.sleep(24 * 60 * 60)  # раз в сутки


# JWT функции
async def create_access_token(shop_data: dict) -> str:
    expires_delta = timedelta(hours=ACCESS_TOKEN_EXPIRE_HOURS)
    expire = datetime.now(timezone.utc) + expires_delta

    payload = {
        "shop_id": shop_data['ID_shop'],
        "shop_name": shop_data['name'],
        "exp": expire,
        "iat": datetime.now(timezone.utc),
        "type": "access"
    }

    token = jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)
    logging.info(f"Created token for shop {shop_data['ID_shop']}, expires at: {expire}")
    return token


async def create_admin_access_token(admin_id: int, login: str) -> str:
    expire = datetime.now(timezone.utc) + timedelta(hours=ACCESS_TOKEN_EXPIRE_HOURS)
    payload = {
        "role": "admin",
        "type": "admin",
        "admin_id": admin_id,
        "login": login,
        "exp": expire,
        "iat": datetime.now(timezone.utc),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


async def verify_token(credentials: HTTPAuthorizationCredentials = Depends(security)) -> TokenData:
    """Верификация JWT токена"""
    try:
        token = credentials.credentials
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])

        shop_id = payload.get("shop_id")
        if shop_id is None:
            raise HTTPException(
                status_code=401,
                detail="Invalid token payload"
            )

        return TokenData(shop_id=shop_id, exp=datetime.fromtimestamp(payload['exp'], tz=timezone.utc))

    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid token")


@app.exception_handler(RateLimitExceeded)
async def rate_limit_handler(request: Request, exc: RateLimitExceeded):
    return JSONResponse(
        status_code=429,
        content={"detail": "Too many requests"}
    )


# Новые эндпоинты аутентификации
@app.post("/auth/login")
@limiter.limit("10/minute")
async def shop_login(request: Request, password_hash: str = Form(...), login: str = Form("login")):
    """Аутентификация точки и выдача токена"""
    try:
        async with await get_db() as conn:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                await cursor.execute(
                    "SELECT ID_shop, name, address, is_active FROM shop WHERE login = %s AND password = %s",
                    (login, password_hash)
                )
                shop = await cursor.fetchone()

                if not shop:
                    # Просто возвращаем ошибку без логирования
                    raise HTTPException(status_code=401, detail="Invalid credentials")

                # Проверяем, активна ли точка
                if not shop['is_active']:
                    raise HTTPException(
                        status_code=403,
                        detail="Shop is inactive. Please contact administrator."
                    )

                # Создаем токен
                access_token = await create_access_token(shop)

                return {
                    "access_token": access_token,
                    "token_type": "bearer",
                    "expires_in": ACCESS_TOKEN_EXPIRE_HOURS * 3600,
                    "shop_info": {
                        "ID_shop": shop['ID_shop'],
                        "name": shop['name'],
                        "address": shop['address']
                    }
                }

    except HTTPException:
        # Пробрасываем HTTP исключения без логирования
        raise
    except Exception as e:
        # Логируем только для админа, но не показываем пользователю
        logging.error(f"Login error: {str(e)}")
        raise HTTPException(status_code=500, detail="Authentication error")


@app.post("/admin/auth/login")
@limiter.limit("5/minute")
async def admin_login(request: Request, credentials: AdminLoginRequest):
    login = credentials.login.strip()
    async with await get_db() as conn:
        async with conn.cursor() as cursor:
            await cursor.execute(
                "SELECT id, login, password_hash FROM admins WHERE login = %s AND is_active = 1 LIMIT 1",
                (login,)
            )
            admin = await cursor.fetchone()

    if not admin or not verify_admin_password(credentials.password, admin["password_hash"]):
        raise HTTPException(status_code=401, detail="Invalid admin credentials")

    access_token = await create_admin_access_token(admin["id"], admin["login"])
    return {
        "access_token": access_token,
        "token_type": "bearer",
        "expires_in": ACCESS_TOKEN_EXPIRE_HOURS * 3600,
        "admin": {"id": admin["id"], "login": admin["login"]},
    }


@app.get("/admin/admins", dependencies=[Depends(verify_admin_key)])
async def list_admins():
    async with await get_db() as conn:
        async with conn.cursor() as cursor:
            await cursor.execute(
                "SELECT id, login, is_active, created_at FROM admins ORDER BY id"
            )
            return await cursor.fetchall()


@app.post("/admin/admins", status_code=201, dependencies=[Depends(verify_admin_key)])
async def create_admin(admin_data: AdminCreateRequest):
    login = admin_data.login.strip()
    if not login or len(login) > 100:
        raise HTTPException(status_code=422, detail="Login must contain 1 to 100 characters")
    if len(admin_data.password) < 8:
        raise HTTPException(status_code=422, detail="Password must contain at least 8 characters")

    try:
        async with await get_db() as conn:
            async with conn.cursor() as cursor:
                await cursor.execute("SELECT id FROM admins WHERE login = %s LIMIT 1", (login,))
                if await cursor.fetchone():
                    raise HTTPException(status_code=409, detail="Admin with this login already exists")
                await cursor.execute(
                    "INSERT INTO admins (login, password_hash) VALUES (%s, %s)",
                    (login, hash_admin_password(admin_data.password))
                )
                await conn.commit()
                return {"id": cursor.lastrowid, "login": login}
    except HTTPException:
        raise
    except Exception as error:
        logging.error("Admin creation failed: %s", error)
        raise HTTPException(status_code=500, detail="Could not create admin")


@app.get("/auth/verify")
async def verify_token_endpoint(current_shop: TokenData = Depends(verify_token)):
    """Эндпоинт для проверки валидности токена"""
    return {
        "valid": True,
        "shop_id": current_shop.shop_id,
        "expires_at": current_shop.exp.isoformat()
    }


# Orders endpoints
@app.get("/orders", response_model=List[dict])
@limiter.limit("30/minute")
async def get_orders(
    request: Request,
    status: List[str] = Query(..., title="Статусы заказов"),
    shop_id: Optional[int] = Query(None, title="ID магазина"),
    current_shop: TokenData = Depends(verify_token)
):
    """Получение заказов для авторизованной точки"""
    if shop_id is not None and shop_id != current_shop.shop_id:
        raise HTTPException(status_code=403, detail="Access denied")
    try:
        async with await get_db() as conn:
            async with conn.cursor() as cursor:
                placeholders = ",".join(["%s"] * len(status))
                query = f"SELECT * FROM `order` WHERE status IN ({placeholders})"
                params = status.copy()

                query += " AND ID_shop = %s"
                params.append(current_shop.shop_id)

                await cursor.execute(query, params)
                result = await cursor.fetchall()
                await conn.commit()
                return result

    except Exception as e:
        logging.error(f"Error: {traceback.format_exc()}")
        raise HTTPException(500, detail="Server error")


@app.get("/orders/{order_id}")
async def get_order(order_id: int, x_api_key: str = Header(None)):
    if x_api_key != INTERNAL_API_KEY:
        raise HTTPException(403)
    async with await get_db() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cursor:
            await cursor.execute("SELECT ID, status FROM `order` WHERE ID = %s", (order_id,))
            order = await cursor.fetchone()
            if not order:
                raise HTTPException(404, detail="Order not found")
            return order


@app.post("/orders/{order_id}/ready")
async def mark_order_ready(order_id: int, current_shop: TokenData = Depends(verify_token)):
    """Пометить заказ как готовый"""
    try:
        async with await get_db() as conn:
            async with conn.cursor() as cursor:
                await conn.begin()
                # Проверяем что заказ принадлежит точке
                await cursor.execute(
                    "SELECT user_id FROM `order` WHERE ID = %s AND ID_shop = %s FOR UPDATE",
                    (order_id, current_shop.shop_id)
                )
                current = await cursor.fetchone()

                if not current:
                    await conn.rollback()
                    raise HTTPException(404, detail="Order not found")

                await cursor.execute(
                    "UPDATE `order` SET status = 'ready' WHERE ID = %s AND ID_shop = %s",
                    (order_id, current_shop.shop_id)
                )
                await conn.commit()
        try:
            await notify_bot(order_id, 'ready')
        except Exception as e:
            logging.error(f"Failed to send 'ready' notification for order {order_id}: {e}")
        return {"status": "ready"}
    except Exception as e:
        logging.error(f"Error in mark_order_ready: {traceback.format_exc()}")
        raise HTTPException(500, detail="Internal server error")


@app.post("/orders/{order_id}/complete")
async def complete_order(order_id: int, current_shop: TokenData = Depends(verify_token)):
    """Завершить заказ (выдать клиенту)"""
    try:
        async with await get_db() as conn:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                await conn.begin()

                await cursor.execute(
                    """SELECT status, user_id, file_path 
                       FROM `order` 
                       WHERE ID = %s AND ID_shop = %s
                       FOR UPDATE""",
                    (order_id, current_shop.shop_id)
                )
                current = await cursor.fetchone()

                if not current:
                    await conn.rollback()
                    raise HTTPException(404, detail="Order not found")

                if current['status'] != 'ready':
                    await conn.rollback()
                    raise HTTPException(
                        400,
                        detail=f"Невозможно завершить заказ в статусе {current['status']}"
                    )

                file_path = os.path.join(UPLOAD_FOLDER, current['file_path'])
                try:
                    if os.path.exists(file_path):
                        os.remove(file_path)
                        logging.info(f"Order file {order_id} deleted: {file_path}")
                except Exception as e:
                    logging.error(f"File deletion error: {str(e)}")

                await cursor.execute(
                    "UPDATE `order` SET status = 'completed' WHERE ID = %s AND ID_shop = %s",
                    (order_id, current_shop.shop_id)
                )
                await conn.commit()
        try:
            await notify_bot(order_id, 'completed')
        except Exception as e:
            logging.error(f"Failed to send 'completed' notification for order {order_id}: {e}")
        return {"status": "completed"}

    except HTTPException:
        raise
    except Exception as e:
        await conn.rollback()
        logging.error(f"Order completion error: {traceback.format_exc()}")
        raise HTTPException(500, detail="Internal server error")


@app.get("/users/{user_id}/active-order")
async def get_active_order(user_id: str, x_api_key: str = Header(None)):
    if x_api_key != INTERNAL_API_KEY:
        raise HTTPException(403)
    async with await get_db() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cursor:
            await cursor.execute("""
                SELECT ID, status FROM `order`
                WHERE user_id = %s AND status = 'waiting_payment'
                LIMIT 1
            """, (user_id,))
            order = await cursor.fetchone()
            return order if order else None


@app.get("/users/{user_id}/onboarding-status")
async def get_onboarding_status(
    user_id: str,
    platform: str = Query(..., description="telegram, vk, max"),
    x_api_key: str = Header(None)
):
    if x_api_key != INTERNAL_API_KEY:
        raise HTTPException(403)
    async with await get_db() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cursor:
            await cursor.execute(
                "SELECT welcomed, agreed FROM user_onboarding WHERE user_id=%s AND platform=%s",
                (user_id, platform)
            )
            row = await cursor.fetchone()
    return {"welcomed": row['welcomed'] if row else False,
            "agreed": row['agreed'] if row else False}


@app.post("/users/{user_id}/onboarding-welcome")
async def set_onboarding_welcome(
    user_id: str,
    platform: str = Query(..., description="telegram, vk, max"),
    x_api_key: str = Header(None)
):
    if x_api_key != INTERNAL_API_KEY:
        raise HTTPException(403)
    async with await get_db() as conn:
        async with conn.cursor() as cursor:
            await cursor.execute(
                "INSERT INTO user_onboarding (user_id, platform, welcomed, welcomed_at) "
                "VALUES (%s, %s, 1, NOW()) ON DUPLICATE KEY UPDATE welcomed=1, welcomed_at=NOW()",
                (user_id, platform)
            )
            await conn.commit()
    return {"status": "ok"}


@app.post("/users/{user_id}/onboarding-agree")
async def set_onboarding_agree(
    user_id: str,
    platform: str = Query(..., description="telegram, vk, max"),
    x_api_key: str = Header(None)
):
    if x_api_key != INTERNAL_API_KEY:
        raise HTTPException(403)
    async with await get_db() as conn:
        async with conn.cursor() as cursor:
            await cursor.execute(
                "INSERT INTO user_onboarding (user_id, platform, agreed, agreed_at) "
                "VALUES (%s, %s, 1, NOW()) ON DUPLICATE KEY UPDATE agreed=1, agreed_at=NOW()",
                (user_id, platform)
            )
            await conn.commit()
    return {"status": "ok"}


@app.get("/users/agreed-ids")
async def get_agreed_user_ids(
    platform: str = Query(..., description="Платформа: telegram, vk, max"),
    x_api_key: str = Header(None)
):
    if x_api_key != INTERNAL_API_KEY:
        raise HTTPException(status_code=403)
    async with await get_db() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cursor:
            await cursor.execute(
                "SELECT user_id FROM user_onboarding WHERE platform = %s AND agreed = 1",
                (platform,)
            )
            rows = await cursor.fetchall()
    return [row['user_id'] for row in rows]


@app.post("/orders")
async def create_order(
        file: UploadFile = File(...),
        ID_shop: int = Form(...),
        price: float = Form(...),
        pages: int = Form(...),
        color: str = Form(...),
        user_id: str = Form(...),
        note: str = Form(''),
        con_code: int = Form(...),
        file_extension: str = Form(...),
        platform: str = Form('telegram'),
        x_api_key: str = Header(None)
):
    if x_api_key != INTERNAL_API_KEY: raise HTTPException(403)
    try:
        async with await get_db() as conn:
            async with conn.cursor() as cursor:
                # Create order record
                await cursor.execute("""
                    INSERT INTO `order` (
                        ID_shop, price, note, con_code, color, status, 
                        user_id, pages, file_extension, file_path, platform
                    ) VALUES (%s, %s, %s, %s, %s, 'created', %s, %s, %s, 'temp', %s)
                """, (
                    ID_shop, price, note, con_code, color,
                    user_id, pages, file_extension, platform
                ))
                order_id = cursor.lastrowid

                # Generate filename
                new_filename = f"order_{order_id}{os.path.splitext(file.filename)[1]}"
                new_path = os.path.join(UPLOAD_FOLDER, new_filename)

                # Save file
                async with aiofiles.open(new_path, 'wb') as f:
                    await f.write(await file.read())

                # Update file path
                await cursor.execute(
                    "UPDATE `order` SET file_path = %s WHERE ID = %s",
                    (new_filename, order_id))

                await conn.commit()
                return JSONResponse(
                    content={"order_id": order_id, "con_code": con_code},
                    status_code=201
                )

    except Exception as e:
        if 'new_path' in locals() and os.path.exists(new_path):
            os.remove(new_path)
        logging.error(f"Order creation error: {traceback.format_exc()}")
        raise HTTPException(500, detail=str(e))


@app.post("/payments/create")
async def create_payment_endpoint(data: PaymentCreateRequest):
    async with await get_db() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cursor:
            await cursor.execute("""
                SELECT *
                FROM `order`
                WHERE ID = %s
            """, (data.order_id,))

            order = await cursor.fetchone()

            if not order:
                raise HTTPException(404, detail="Order not found")

            if order['status'] != 'created':
                raise HTTPException(400, detail=f"Cannot create payment for order with status '{order['status']}'")

    franchise_id = await get_franchise_id_by_shop(order['ID_shop'])
    creds = await get_franchise_credentials(franchise_id)

    Configuration.account_id = creds["shop_id"]
    Configuration.secret_key = creds["secret_key"]

    idempotence_key = str(uuid.uuid4())

    payment = Payment.create({
        "amount": {
            "value": f"{order['price']:.2f}",
            "currency": "RUB"
        },
        "capture": True,
        "confirmation": {
            "type": "redirect",
            "return_url": f"{API_URL}/payment-return?order_id={order['ID']}"
        },
        "metadata": {
            "order_id": str(order["ID"]),
            "shop_id": str(order["ID_shop"])
        },
        "description": f"Оплата заказа #{order['ID']}"
    }, idempotence_key)

    async with await get_db() as conn:
        async with conn.cursor() as cursor:
            await cursor.execute("""
                UPDATE `order`
                SET payment_id = %s,
                    status = 'waiting_payment',
                    payment_status = %s,
                    idempotence_key = %s,
                    payment_amount = NULL
                WHERE ID = %s
            """, (
                payment.id,
                payment.status,
                idempotence_key,
                data.order_id
            ))
            await conn.commit()

    logging.info(f"Created payment {payment.id} for order {data.order_id}. Status: waiting_payment")

    return {
        "confirmation_url": payment.confirmation.confirmation_url
    }


@app.post("/admin/shops", status_code=201, dependencies=[Depends(verify_admin_key)])
async def create_shop(shop: ShopCreate):
    """Создание нового магазина (доступно без авторизации для админ-приложения)"""
    if not shop.login.strip():
        raise HTTPException(status_code=422, detail="Login cannot be empty")
    if len(shop.login.strip()) > 100:
        raise HTTPException(status_code=422, detail="Login cannot exceed 100 characters")
    try:
        async with await get_db() as conn:
            async with conn.cursor() as cursor:
                # Проверяем уникальность пароля (хеша)
                await cursor.execute("SELECT ID_shop FROM shop WHERE password = %s", (shop.password,))
                existing = await cursor.fetchone()
                if existing:
                    raise HTTPException(status_code=409, detail="Shop with this password already exists")

                # Вставляем нового магазина
                await cursor.execute("""
                    INSERT INTO shop (name, address, w_hours, price_bw, price_cl, login, password, franchise_id)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """, (
                shop.name, shop.address, shop.w_hours, shop.price_bw, shop.price_cl, shop.login.strip(), shop.password, shop.franchise_id))
                await conn.commit()
                return {"message": "Shop created successfully", "id": cursor.lastrowid}
    except HTTPException:
        raise
    except Exception as e:
        logging.error(f"Error creating shop: {traceback.format_exc()}")
        raise HTTPException(500, detail="Internal server error")


@app.get("/admin/franchise", response_model=List[FranchiseOut], dependencies=[Depends(verify_admin_key)])
async def get_franchises():
    async with await get_db() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cursor:
            await cursor.execute("SELECT id, name FROM franchise WHERE is_active = 1")
            franchises = await cursor.fetchall()
            return franchises


# Эндпоинт для получения одного магазина (без пароля)
@app.get("/admin/shops/{shop_id}", dependencies=[Depends(verify_admin_key)])
async def get_shop_by_id(shop_id: int):
    async with await get_db() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cursor:
            await cursor.execute("""
                SELECT ID_shop, name, address, w_hours, price_bw, price_cl, login, franchise_id, is_active
                FROM shop WHERE ID_shop = %s
            """, (shop_id,))
            shop = await cursor.fetchone()
            if not shop:
                raise HTTPException(404, detail="Shop not found")
            return shop


# Эндпоинт для обновления магазина (PATCH)
@app.patch("/admin/shops/{shop_id}", dependencies=[Depends(verify_admin_key)])
async def update_shop(shop_id: int, update_data: ShopUpdate):
    async with await get_db() as conn:
        async with conn.cursor() as cursor:
            # Проверяем существование магазина
            await cursor.execute("SELECT ID_shop FROM shop WHERE ID_shop = %s", (shop_id,))
            if not await cursor.fetchone():
                raise HTTPException(404, detail="Shop not found")

            # Формируем динамический запрос на обновление
            fields = []
            values = []
            if update_data.name is not None:
                fields.append("name = %s")
                values.append(update_data.name)
            if update_data.address is not None:
                fields.append("address = %s")
                values.append(update_data.address)
            if update_data.w_hours is not None:
                fields.append("w_hours = %s")
                values.append(update_data.w_hours)
            if update_data.price_bw is not None:
                fields.append("price_bw = %s")
                values.append(update_data.price_bw)
            if update_data.price_cl is not None:
                fields.append("price_cl = %s")
                values.append(update_data.price_cl)
            if update_data.login is not None:
                if not update_data.login.strip():
                    raise HTTPException(status_code=422, detail="Login cannot be empty")
                if len(update_data.login.strip()) > 100:
                    raise HTTPException(status_code=422, detail="Login cannot exceed 100 characters")
                fields.append("login = %s")
                values.append(update_data.login.strip())
            if update_data.franchise_id is not None:
                fields.append("franchise_id = %s")
                values.append(update_data.franchise_id)
            if update_data.is_active is not None:
                fields.append("is_active = %s")
                values.append(update_data.is_active)
            if update_data.password is not None and update_data.password.strip():
                # Если передан новый пароль (не пустой), хешируем его
                fields.append("password = %s")
                values.append(update_data.password)  # предполагаем, что уже хеш

            if not fields:
                return {"message": "No fields to update"}

            query = f"UPDATE shop SET {', '.join(fields)} WHERE ID_shop = %s"
            values.append(shop_id)

            await cursor.execute(query, values)
            await conn.commit()

            return {"message": "Shop updated successfully"}


@app.get("/admin/shops", dependencies=[Depends(verify_admin_key)])
async def get_shops():
    """Получение списка магазинов (приватный эндпоинт для редактирования точек)"""
    try:
        async with await get_db() as conn:
            async with conn.cursor() as cursor:
                await cursor.execute("SELECT name, ID_shop, address, login, is_active FROM shop")
                shops = await cursor.fetchall()
                return shops or []
    except Exception as e:
        logging.error(f"Error: {traceback.format_exc()}")
        raise HTTPException(500, detail="Server error")


def get_log_source_files(source_id: str) -> List[Path]:
    source = LOG_SOURCES.get(source_id)
    if not source:
        return []

    files = []
    seen = set()
    for directory in source["dirs"]:
        base_path = Path(directory) / source["filename"]
        for suffix in ("", ".1", ".2", ".3", ".4", ".5"):
            path = Path(f"{base_path}{suffix}")
            try:
                resolved = path.resolve()
                if resolved in seen or not resolved.is_file():
                    continue
                seen.add(resolved)
                files.append(resolved)
            except OSError:
                continue
    return sorted(files, key=lambda item: (item.name != source["filename"], item.name))


def cleanup_expired_log_exports() -> None:
    LOG_EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    cutoff = datetime.now(timezone.utc).timestamp() - LOG_EXPORT_RETENTION.total_seconds()
    for archive_path in LOG_EXPORT_DIR.glob("*.zip"):
        try:
            if archive_path.stat().st_mtime < cutoff:
                archive_path.unlink()
        except OSError as error:
            logging.warning("Could not remove expired log export %s: %s", archive_path.name, error)


async def clean_log_exports_periodically() -> None:
    while True:
        await asyncio.sleep(600)
        cleanup_expired_log_exports()


def read_log_export_manifest(archive_path: Path) -> Optional[dict]:
    try:
        with zipfile.ZipFile(archive_path, "r") as archive:
            manifest = json.loads(archive.read("export.json").decode("utf-8"))
            return manifest if isinstance(manifest, dict) else None
    except (OSError, KeyError, zipfile.BadZipFile, json.JSONDecodeError):
        return None


def log_export_response(archive_path: Path, manifest: dict) -> dict:
    return {
        "id": archive_path.stem,
        "created_at": manifest.get("created_at"),
        "expires_at": manifest.get("expires_at"),
        "sources": manifest.get("sources", []),
        "file_count": manifest.get("file_count", 0),
        "size_bytes": archive_path.stat().st_size,
    }


def validated_log_export_path(export_id: str) -> Path:
    try:
        if uuid.UUID(export_id).hex != export_id.lower():
            raise ValueError("Invalid export id")
    except (ValueError, AttributeError):
        raise HTTPException(status_code=404, detail="Log export not found")
    return LOG_EXPORT_DIR / f"{export_id}.zip"


@app.get("/admin/log-sources", dependencies=[Depends(verify_admin_key)])
async def list_log_sources():
    result = []
    for source_id, source in LOG_SOURCES.items():
        files = get_log_source_files(source_id)
        result.append({
            "id": source_id,
            "name": source["name"],
            "available": bool(files),
            "file_count": len(files),
            "size_bytes": sum(path.stat().st_size for path in files),
        })
    return result


@app.get("/admin/log-exports", dependencies=[Depends(verify_admin_key)])
async def list_log_exports():
    cleanup_expired_log_exports()
    result = []
    for archive_path in LOG_EXPORT_DIR.glob("*.zip"):
        manifest = read_log_export_manifest(archive_path)
        if manifest:
            result.append(log_export_response(archive_path, manifest))
    return sorted(result, key=lambda item: item["created_at"] or "", reverse=True)


@app.post("/admin/log-exports", status_code=201, dependencies=[Depends(verify_admin_key)])
async def create_log_export(export_request: LogExportRequest):
    source_ids = list(dict.fromkeys(export_request.sources))
    if not source_ids:
        raise HTTPException(status_code=422, detail="Select at least one log source")
    unknown_sources = [source_id for source_id in source_ids if source_id not in LOG_SOURCES]
    if unknown_sources:
        raise HTTPException(status_code=422, detail="Unknown log source")

    selected_sources = []
    for source_id in source_ids:
        source = LOG_SOURCES[source_id]
        files = get_log_source_files(source_id)
        if not files:
            raise HTTPException(status_code=404, detail=f"Log file is unavailable: {source['name']}")
        selected_sources.append((source_id, source["name"], files))

    export_id = uuid.uuid4().hex
    archive_path = LOG_EXPORT_DIR / f"{export_id}.zip"
    created_at = datetime.now(timezone.utc)
    expires_at = created_at + LOG_EXPORT_RETENTION
    manifest_sources = []
    file_count = 0

    try:
        def build_archive():
            nonlocal file_count
            with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                for source_id, source_name, paths in selected_sources:
                    exported_names = []
                    for index, file_path in enumerate(paths, start=1):
                        archive_name = f"{source_id}/{index}-{file_path.parent.name}/{file_path.name}"
                        log_contents = file_path.read_bytes()
                        log_contents = TELEGRAM_FILE_URL_SECRET.sub(
                            b"https://api.telegram.org/file/bot[REDACTED]", log_contents
                        )
                        archive.writestr(archive_name, log_contents)
                        exported_names.append(archive_name)
                        file_count += 1
                    manifest_sources.append({"id": source_id, "name": source_name, "files": exported_names})

                manifest = {
                    "created_at": created_at.isoformat(),
                    "expires_at": expires_at.isoformat(),
                    "sources": manifest_sources,
                    "file_count": file_count,
                }
                archive.writestr("export.json", json.dumps(manifest, ensure_ascii=False, indent=2))

        await asyncio.to_thread(build_archive)
    except Exception as error:
        archive_path.unlink(missing_ok=True)
        logging.error("Could not create log export: %s", error)
        raise HTTPException(status_code=500, detail="Could not create log export")

    manifest = {
        "created_at": created_at.isoformat(),
        "expires_at": expires_at.isoformat(),
        "sources": manifest_sources,
        "file_count": file_count,
    }
    return log_export_response(archive_path, manifest)


@app.get("/admin/log-exports/{export_id}/download", dependencies=[Depends(verify_admin_key)])
async def download_log_export(export_id: str):
    cleanup_expired_log_exports()
    archive_path = validated_log_export_path(export_id)
    if not archive_path.is_file():
        raise HTTPException(status_code=404, detail="Log export not found or expired")
    return FileResponse(
        archive_path,
        media_type="application/zip",
        filename=f"send-to-print-logs-{export_id[:8]}.zip",
    )


@app.delete("/admin/log-exports/{export_id}", dependencies=[Depends(verify_admin_key)])
async def delete_log_export(export_id: str):
    archive_path = validated_log_export_path(export_id)
    if not archive_path.is_file():
        raise HTTPException(status_code=404, detail="Log export not found or expired")
    archive_path.unlink()
    return {"deleted": True}


# Shops endpoints
@app.get("/shops")
@limiter.limit("50/minute")
async def get_shops(request: Request, x_api_key: str = Header(None)):
    """Получение списка магазинов (публичный эндпоинт для бота)"""
    if x_api_key != INTERNAL_API_KEY: raise HTTPException(403)
    try:
        async with await get_db() as conn:
            async with conn.cursor() as cursor:
                await cursor.execute("SELECT name, ID_shop, address FROM shop WHERE is_active = 1")
                shops = await cursor.fetchall()
                return shops or JSONResponse(
                    content={"message": "No shops found"},
                    status_code=404
                )
    except Exception as e:
        logging.error(f"Error: {traceback.format_exc()}")
        raise HTTPException(500, detail="Server error")


@app.get("/shops/{shop_name}")
async def get_shop(shop_name: str, x_api_key: str = Header(None)):
    """Получение информации о магазине (публичный эндпоинт для бота)"""
    if x_api_key != INTERNAL_API_KEY: raise HTTPException(403)
    try:
        async with await get_db() as conn:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                await cursor.execute(
                    "SELECT name, ID_shop, address, w_hours, price_bw, price_cl FROM shop WHERE name = %s AND is_active = 1",
                    (shop_name,)
                )
                shop = await cursor.fetchone()
                if not shop:
                    raise HTTPException(status_code=404, detail="Shop not found")
                return shop
    except HTTPException as he:
        raise he
    except Exception as e:
        logging.error(f"Error: {traceback.format_exc()}")
        raise HTTPException(500, detail="Server error")


@app.get("/shop/{password_hash}")
async def get_shop_by_password(password_hash: str, current_shop: TokenData = Depends(verify_token)):
    """Получение магазина по паролю (только для авторизованных точек)"""
    try:
        async with await get_db() as conn:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                await cursor.execute(
                    "SELECT ID_shop, name, address FROM shop WHERE password = %s",
                    (password_hash,)
                )
                shop = await cursor.fetchone()
                if not shop:
                    return JSONResponse(
                        content={"detail": "Invalid password"},
                        status_code=401
                    )
                return shop
    except Exception as e:
        logging.error(f"Error: {traceback.format_exc()}")
        raise HTTPException(500, detail="Server error")


@app.post("/admin/franchise", status_code=201, dependencies=[Depends(verify_admin_key)])
async def create_franchise(franchise: FranchiseCreate):
    try:
        encrypted_secret = encrypt_value(franchise.yk_secret_key)

        async with await get_db() as conn:
            async with conn.cursor() as cursor:
                await cursor.execute("""
                    INSERT INTO franchise (name, yk_shop_id, yk_secret_key)
                    VALUES (%s, %s, %s)
                """, (
                    franchise.name,
                    franchise.yk_shop_id,
                    encrypted_secret
                ))
                await conn.commit()

        return {"message": "Franchise created successfully"}

    except Exception as e:
        logging.error(f"Franchise creation error: {traceback.format_exc()}")
        raise HTTPException(500, detail="Internal server error")


@app.get("/users/all-ids")
async def get_all_user_ids(
    x_api_key: str = Header(None),
    platform: Optional[str] = Query(None, description="Фильтр по платформе (telegram или vk)")
):
    if not INTERNAL_API_KEY or x_api_key != INTERNAL_API_KEY:
        logging.warning("Unauthorized access attempt to user IDs")
        raise HTTPException(status_code=403, detail="Access denied")

    try:
        async with await get_db() as conn:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                if platform:
                    query = "SELECT DISTINCT user_id FROM `order` WHERE platform = %s AND user_id IS NOT NULL"
                    await cursor.execute(query, (platform,))
                else:
                    query = "SELECT DISTINCT user_id FROM `order` WHERE user_id IS NOT NULL"
                    await cursor.execute(query)
                result = await cursor.fetchall()
                return [row['user_id'] for row in result]
    except Exception as e:
        logging.error(f"DB Error in get_all_user_ids: {traceback.format_exc()}")
        raise HTTPException(500, detail="Database error")


# Files endpoint
@app.get("/files/{filename}")
@limiter.limit("10/minute")
async def get_file(
        request: Request,
        filename: str,
        current_shop: TokenData = Depends(verify_token)
):
    """Защищенный доступ к файлам - только для авторизованных точек"""
    try:
        # Проверяем, принадлежит ли файл заказа текущей точке
        async with await get_db() as conn:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                await cursor.execute("""
                    SELECT o.ID_shop 
                    FROM `order` o 
                    WHERE o.file_path = %s AND o.ID_shop = %s
                """, (filename, current_shop.shop_id))
                order = await cursor.fetchone()

                if not order:
                    raise HTTPException(
                        status_code=403,
                        detail="Access denied - file does not belong to your shop"
                    )

        file_path = os.path.join(UPLOAD_FOLDER, filename)
        if not os.path.exists(file_path):
            raise HTTPException(404, detail="File not found")

        return FileResponse(file_path)

    except HTTPException:
        raise
    except Exception as e:
        logging.error(f"File access error: {traceback.format_exc()}")
        raise HTTPException(500, detail="Server error")


# payment endpoints
@app.post("/yookassa/webhook")
async def yookassa_webhook(request: Request):
    try:
        event_json = await request.json()
        notification_object = event_json.get("object", {})
        payment_id = notification_object.get("id")

        if not payment_id:
            return {"status": "ok"}

        # Получаем соединение с БД
        async with await get_db() as conn:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                # Исправленный запрос: связываем order → shop → franchise
                await cursor.execute("""
                    SELECT o.ID, o.ID_shop, o.status, o.payment_status, o.file_path,
                           f.yk_shop_id, f.yk_secret_key
                    FROM `order` o
                    JOIN shop s ON o.ID_shop = s.ID_shop
                    JOIN franchise f ON s.franchise_id = f.id
                    WHERE o.payment_id = %s
                """, (payment_id,))
                order = await cursor.fetchone()

                if not order:
                    logging.warning(f"Order with payment_id {payment_id} not found")
                    return {"status": "ok"}

                # Проверяем, не обработан ли уже этот платёж
                if order['payment_status'] == 'succeeded':
                    logging.info(f"Payment {payment_id} already processed")
                    return {"status": "ok"}

                # Конфигурируем SDK ЮKassa
                try:
                    secret_key = decrypt_value(order['yk_secret_key'])  # используем существующую функцию
                except Exception as e:
                    logging.error(f"Failed to decrypt secret key: {e}")
                    return {"status": "error"}, 500

                Configuration.account_id = order['yk_shop_id']
                Configuration.secret_key = secret_key

                # Проверяем статус платежа напрямую в ЮKassa
                payment_from_yk = Payment.find_one(payment_id)

                # Обрабатываем только событие payment.succeeded
                if payment_from_yk.status == "succeeded":
                    # Получаем фактическую сумму из платежа (всегда передаётся в YooKassa)
                    amount_value = payment_from_yk.amount.value
                    if amount_value:
                        payment_amount = Decimal(amount_value)
                    else:
                        payment_amount = None
                        logging.warning(f"Payment {payment_id} has no amount value")

                    # Проверяем, что заказ ещё в статусе waiting_payment (идемпотентность)
                    if order['status'] == 'waiting_payment':
                        await cursor.execute("""
                            UPDATE `order`
                            SET status = 'paid',
                                payment_status = 'succeeded',
                                paid_at = NOW(),
                                payment_amount = %s
                            WHERE ID = %s AND status = 'waiting_payment'
                        """, (payment_amount, order['ID']))
                        await conn.commit()
                        logging.info(f"Order {order['ID']} marked as PAID with amount {payment_amount}")

                        # Отправляем уведомления
                        try:
                            await notify_bot(order['ID'], "paid")
                        except Exception as e:
                            logging.error(f"Failed to send 'paid' notification for order {order['ID']}: {e}")

                elif payment_from_yk.status == "canceled":
                    if order['status'] == 'waiting_payment':
                        await cursor.execute("""
                            UPDATE `order`
                            SET status = 'canceled',
                                payment_status = 'canceled'
                            WHERE ID = %s
                        """, (order['ID'],))
                        await conn.commit()

                        if order.get('file_path'):
                            await delete_order_file(order['ID'], order['file_path'])

                        # Определяем причину отмены (если нужно различать)
                        cancellation_details = getattr(payment_from_yk, 'cancellation_details', None)
                        notify_status = 'canceled'
                        if cancellation_details and cancellation_details.reason == 'expired_on_confirmation':
                            notify_status = 'expired'
                        try:
                            await notify_bot(order['ID'], notify_status)
                        except Exception as e:
                            logging.error(f"Failed to send '{notify_status}' notification for order {order['ID']}: {e}")
        return {"status": "ok"}

    except Exception as e:
        logging.error(f"Webhook error: {e}", exc_info=True)
        return {"status": "ok"}  # Всегда возвращаем 200 для ЮKassa


@app.post("/admin/orders/{order_id}/cancel")
async def admin_cancel_order(order_id: int, x_api_key: str = Header(None)):
    """
    Эндпоинт для отмены заказа по запросу от бота (административный).
    Используется для принудительной отмены заказа, если он не был отменён вебхуком.
    """
    if not INTERNAL_API_KEY or x_api_key != INTERNAL_API_KEY:
        logging.warning(f"Unauthorized access attempt to cancel order {order_id}")
        raise HTTPException(status_code=403, detail="Access denied")

    async with await get_db() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cursor:
            await cursor.execute("SELECT status, file_path FROM `order` WHERE ID = %s", (order_id,))
            order = await cursor.fetchone()
            if not order:
                raise HTTPException(404, detail="Order not found")

            if order['status'] != 'waiting_payment':
                return {"status": "already_processed", "current_status": order['status']}

            await cursor.execute("""
                UPDATE `order`
                SET status = 'canceled',
                    payment_status = 'canceled'
                WHERE ID = %s
            """, (order_id,))
            await conn.commit()

            if order.get('file_path'):
                await delete_order_file(order_id, order['file_path'])

            try:
                await notify_bot(order_id, "canceled")
            except Exception as e:
                logging.error(f"Failed to send 'canceled' notification for order {order_id}: {e}")

    return {"status": "canceled"}


@app.get("/payment-return", response_class=RedirectResponse)
async def payment_return(order_id: int = Query(...)):
    """
    Этот эндпоинт принимает пользователя от YooKassa после оплаты
    и немедленно перенаправляет его в Telegram-бота.
    """
    try:
        async with await get_db() as conn:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                await cursor.execute("SELECT platform FROM `order` WHERE ID = %s", (order_id,))
                order = await cursor.fetchone()
                if not order:
                    logging.warning(f"Order {order_id} not found, redirecting to Telegram by default")
                    return JSONResponse(status_code=200, content={"status": "ok"})
                platform = order.get("platform", "telegram")
                # if platform == "telegram":
                #     bot_url = TELEGRAM_BOT_URL
                if platform == "telegram":
                    bot_username = "print_there_bot"
                    tg_url = f"tg://resolve?domain={bot_username}"
                    web_url = f"https://t.me/{bot_username}"

                    html_content = f"""<!DOCTYPE html>ч
                <html>
                <head>
                    <meta charset="UTF-8">
                    <title>Перенаправление в Telegram</title>
                    <meta http-equiv="refresh" content="0; url={tg_url}">
                    <script>
                        // Пытаемся открыть Telegram
                        window.location.href = "{tg_url}";
                        // Если через 1 секунду всё ещё на странице, переходим на веб-версию
                        setTimeout(function() {{
                            window.location.href = "{web_url}";
                        }}, 1000);
                    </script>
                </head>
                <body>
                    <p>Перенаправление в Telegram... Если не открывается, <a href="{tg_url}">нажмите здесь</a>.</p>
                    <p>Если Telegram не установлен, <a href="{web_url}">откройте в браузере</a>.</p>
                </body>
                </html>"""
                    return HTMLResponse(content=html_content, status_code=302)
                elif platform == "vk":
                    bot_url = VK_BOT_URL
                elif platform == "max":
                    bot_url = MAX_BOT_URL
                else:
                    bot_url = TELEGRAM_BOT_URL
                return RedirectResponse(url=bot_url, status_code=302)

    except Exception as e:
        logging.error(f"Error in payment-return: {e}")
        return JSONResponse(status_code=200, content={"status": "ok"})


ADMIN_PANEL_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "admin"))
app.mount("/admin-panel", StaticFiles(directory=ADMIN_PANEL_DIR, html=True), name="admin-panel")


if __name__ == "__main__":
    import uvicorn
    host = os.getenv("API_HOST")
    port = int(os.getenv("API_PORT"))
    uvicorn.run(app, host=host, port=port, log_config=LOGGING_CONFIG)
