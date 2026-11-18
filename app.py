import os
import re
import secrets
import sqlite3
from io import BytesIO
from decimal import Decimal, InvalidOperation
from functools import wraps
from urllib.parse import urlsplit
from xml.sax.saxutils import escape

import click
from flask import (
    Flask,
    abort,
    flash,
    g,
    redirect,
    render_template,
    request,
    send_file,
    send_from_directory,
    session,
    url_for,
)
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename


EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
CATEGORIES = ("Art", "Clothing", "Food", "Home", "Jewelry", "Tech", "Other")
ROLES = ("user", "vendor", "shop")
ACCOUNT_ROLE_OPTIONS = (
    ("user", "Shopper"),
    ("vendor", "Vendor"),
    ("shop", "Shop owner"),
    ("driver", "Driver"),
    ("admin", "Admin"),
)
MAX_IMAGE_SIZE = 5 * 1024 * 1024
PRODUCTS_PER_PAGE = 5
MOBILE_NUMBER_PATTERN = re.compile(r"^\+?[0-9().\s-]{7,30}$")
DELIVERY_STATUS_LABELS = {
    "pending": "Awaiting driver",
    "assigned": "Assigned",
    "out_for_delivery": "Out for delivery",
    "delivered": "Delivered",
}


def _validate_image_url(value, label):
    value = value.strip()
    if len(value) > 500:
        return value, "%s URL must be 500 characters or fewer." % label
    if value:
        try:
            parsed = urlsplit(value)
        except ValueError:
            return value, "Enter a valid %s URL." % label.lower()
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return value, "Enter a valid %s URL." % label.lower()
    return value, None


def validate_shop_form(form):
    name = form.get("name", "").strip()
    mobile_number = form.get("mobile_number", "").strip()
    description = form.get("description", "").strip()
    banner_url, url_error = _validate_image_url(form.get("banner_url", ""), "Banner")
    logo_url, logo_error = _validate_image_url(form.get("logo_url", ""), "Logo")
    errors = []
    if not name or len(name) > 100:
        errors.append("Shop name must be between 1 and 100 characters.")
    digit_count = sum(character.isdigit() for character in mobile_number)
    if mobile_number and (
        len(mobile_number) > 30
        or not MOBILE_NUMBER_PATTERN.fullmatch(mobile_number)
        or not 7 <= digit_count <= 15
    ):
        errors.append("Enter a valid mobile number with 7 to 15 digits.")
    if len(description) > 1000:
        errors.append("Shop description must be 1000 characters or fewer.")
    if url_error:
        errors.append(url_error)
    if logo_error:
        errors.append(logo_error)
    return {
        "name": name,
        "mobile_number": mobile_number,
        "description": description,
        "banner_url": banner_url,
        "logo_url": logo_url,
    }, errors


def validate_product_form(form, default_is_available=1):
    name = form.get("name", "").strip()
    description = form.get("description", "").strip()
    category = form.get("category", "")
    is_available = form.get("is_available", str(default_is_available))
    image_url, url_error = _validate_image_url(form.get("image_url", ""), "Product image")
    errors = []
    if not name or len(name) > 100:
        errors.append("Product name must be between 1 and 100 characters.")
    if len(description) > 1000:
        errors.append("Product description must be 1000 characters or fewer.")
    if category not in CATEGORIES:
        errors.append("Choose a valid product category.")
    if is_available not in ("0", "1"):
        errors.append("Choose whether the product is available.")
        is_available = str(default_is_available)
    if url_error:
        errors.append(url_error)
    try:
        price = Decimal(form.get("price", "").strip())
        if not price.is_finite() or price <= 0 or price > Decimal("999999999.99"):
            raise InvalidOperation
        if price.as_tuple().exponent < -2:
            errors.append("Price can have no more than two decimal places.")
    except (InvalidOperation, ValueError):
        errors.append("Enter a valid positive price.")
        price = Decimal("0")
    return {
        "name": name,
        "description": description,
        "category": category,
        "image_url": image_url,
        "price_cents": int(price * 100),
        "is_available": int(is_available),
    }, errors


def create_app(test_config=None):
    app = Flask(__name__, instance_relative_config=True)
    app.config.from_mapping(
        SECRET_KEY=os.environ.get("MARKET_SECRET_KEY", "local-market-development-key"),
        DATABASE=os.path.join(app.instance_path, "market.sqlite"),
        UPLOAD_FOLDER=os.path.join(app.instance_path, "uploads"),
        MAX_CONTENT_LENGTH=MAX_IMAGE_SIZE,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
    )
    if test_config:
        app.config.update(test_config)
    os.makedirs(app.instance_path, exist_ok=True)

    def get_db():
        if "db" not in g:
            g.db = sqlite3.connect(app.config["DATABASE"])
            g.db.row_factory = sqlite3.Row
            g.db.execute("PRAGMA foreign_keys = ON")
        return g.db

    def init_db():
        get_db().executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK (role IN ('user', 'vendor', 'admin', 'shop', 'driver')),
                is_enabled INTEGER NOT NULL DEFAULT 1 CHECK (is_enabled IN (0, 1)),
                driver_coin_balance INTEGER NOT NULL DEFAULT 0 CHECK (driver_coin_balance >= 0)
            );
            CREATE TABLE IF NOT EXISTS shops (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
                name TEXT NOT NULL,
                mobile_number TEXT NOT NULL DEFAULT '',
                description TEXT NOT NULL DEFAULT '',
                banner_url TEXT NOT NULL DEFAULT '',
                logo_url TEXT NOT NULL DEFAULT '',
                is_enabled INTEGER NOT NULL DEFAULT 1 CHECK (is_enabled IN (0, 1))
            );
            CREATE TABLE IF NOT EXISTS products (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                shop_id INTEGER NOT NULL REFERENCES shops(id) ON DELETE CASCADE,
                name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                category TEXT NOT NULL,
                price_cents INTEGER NOT NULL CHECK (price_cents > 0),
                image_url TEXT NOT NULL DEFAULT '',
                is_available INTEGER NOT NULL DEFAULT 1 CHECK (is_available IN (0, 1)),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS cart_items (
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
                quantity INTEGER NOT NULL CHECK (quantity BETWEEN 1 AND 99),
                PRIMARY KEY (user_id, product_id)
            );
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                customer_name TEXT NOT NULL,
                customer_email TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                total_cents INTEGER NOT NULL CHECK (total_cents >= 0),
                assigned_driver_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
                delivery_status TEXT NOT NULL DEFAULT 'pending'
                    CHECK (delivery_status IN ('pending', 'assigned', 'out_for_delivery', 'delivered')),
                driver_coin_reward INTEGER NOT NULL DEFAULT 0
                    CHECK (driver_coin_reward >= 0)
            );
            CREATE TABLE IF NOT EXISTS driver_assignment_state (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                last_driver_id INTEGER REFERENCES users(id) ON DELETE SET NULL
            );
            CREATE TABLE IF NOT EXISTS order_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
                shop_id INTEGER REFERENCES shops(id) ON DELETE SET NULL,
                product_name TEXT NOT NULL,
                shop_name TEXT NOT NULL,
                shop_mobile_number TEXT NOT NULL DEFAULT '',
                quantity INTEGER NOT NULL CHECK (quantity BETWEEN 1 AND 99),
                unit_price_cents INTEGER NOT NULL CHECK (unit_price_cents > 0)
            );
            """
        )
        get_db().execute(
            """INSERT OR IGNORE INTO driver_assignment_state (id, last_driver_id)
               VALUES (1, NULL)"""
        )
        user_columns = {
            row["name"] for row in get_db().execute("PRAGMA table_info(users)").fetchall()
        }
        if "is_enabled" not in user_columns:
            get_db().execute(
                """ALTER TABLE users
                   ADD COLUMN is_enabled INTEGER NOT NULL DEFAULT 1
                   CHECK (is_enabled IN (0, 1))"""
            )
        if "driver_coin_balance" not in user_columns:
            get_db().execute(
                """ALTER TABLE users
                   ADD COLUMN driver_coin_balance INTEGER NOT NULL DEFAULT 0
                   CHECK (driver_coin_balance >= 0)"""
            )
        shop_columns = {
            row["name"] for row in get_db().execute("PRAGMA table_info(shops)").fetchall()
        }
        if "mobile_number" not in shop_columns:
            get_db().execute(
                "ALTER TABLE shops ADD COLUMN mobile_number TEXT NOT NULL DEFAULT ''"
            )
        if "logo_url" not in shop_columns:
            get_db().execute("ALTER TABLE shops ADD COLUMN logo_url TEXT NOT NULL DEFAULT ''")
        if "is_enabled" not in shop_columns:
            get_db().execute(
                """ALTER TABLE shops
                   ADD COLUMN is_enabled INTEGER NOT NULL DEFAULT 1
                   CHECK (is_enabled IN (0, 1))"""
            )
        product_columns = {
            row["name"] for row in get_db().execute("PRAGMA table_info(products)").fetchall()
        }
        if "is_available" not in product_columns:
            get_db().execute(
                """ALTER TABLE products
                   ADD COLUMN is_available INTEGER NOT NULL DEFAULT 1
                   CHECK (is_available IN (0, 1))"""
            )
        order_columns = {
            row["name"] for row in get_db().execute(
                "PRAGMA table_info(orders)"
            ).fetchall()
        }
        if "assigned_driver_id" not in order_columns:
            get_db().execute(
                """ALTER TABLE orders
                   ADD COLUMN assigned_driver_id INTEGER REFERENCES users(id)
                   ON DELETE SET NULL"""
            )
        if "delivery_status" not in order_columns:
            get_db().execute(
                """ALTER TABLE orders
                   ADD COLUMN delivery_status TEXT NOT NULL DEFAULT 'pending'
                   CHECK (delivery_status IN (
                       'pending', 'assigned', 'out_for_delivery', 'delivered'
                   ))"""
            )
        if "driver_coin_reward" not in order_columns:
            get_db().execute(
                """ALTER TABLE orders
                   ADD COLUMN driver_coin_reward INTEGER NOT NULL DEFAULT 0
                   CHECK (driver_coin_reward >= 0)"""
            )
        order_item_columns = {
            row["name"] for row in get_db().execute(
                "PRAGMA table_info(order_items)"
            ).fetchall()
        }
        if "shop_id" not in order_item_columns:
            get_db().execute(
                """ALTER TABLE order_items
                   ADD COLUMN shop_id INTEGER REFERENCES shops(id) ON DELETE SET NULL"""
            )
        if "shop_mobile_number" not in order_item_columns:
            get_db().execute(
                """ALTER TABLE order_items
                   ADD COLUMN shop_mobile_number TEXT NOT NULL DEFAULT ''"""
            )
        get_db().commit()
        db = get_db()
        users_schema = db.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'users'"
        ).fetchone()["sql"].lower()
        if "'shop'" not in users_schema or "'driver'" not in users_schema:
            db.execute("PRAGMA foreign_keys = OFF")
            db.execute("BEGIN")
            db.execute(
                """CREATE TABLE users_replacement (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    email TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL CHECK (role IN ('user', 'vendor', 'admin', 'shop', 'driver')),
                    is_enabled INTEGER NOT NULL DEFAULT 1 CHECK (is_enabled IN (0, 1)),
                    driver_coin_balance INTEGER NOT NULL DEFAULT 0
                        CHECK (driver_coin_balance >= 0)
                )"""
            )
            db.execute(
                """INSERT INTO users_replacement
                   (id, name, email, password_hash, role, is_enabled, driver_coin_balance)
                   SELECT id, name, email, password_hash, role, is_enabled,
                          driver_coin_balance FROM users"""
            )
            db.execute("DROP TABLE users")
            db.execute("ALTER TABLE users_replacement RENAME TO users")
            db.commit()
            db.execute("PRAGMA foreign_keys = ON")

        for index in db.execute("PRAGMA index_list(shops)").fetchall():
            if not index["unique"]:
                continue
            indexed_columns = [
                row["name"] for row in db.execute(
                    'PRAGMA index_info("%s")' % index["name"].replace('"', '""')
                ).fetchall()
            ]
            if indexed_columns == ["owner_id"]:
                db.execute("PRAGMA foreign_keys = OFF")
                db.execute(
                    """CREATE TABLE shops_replacement (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        owner_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
                        name TEXT NOT NULL,
                        mobile_number TEXT NOT NULL DEFAULT '',
                        description TEXT NOT NULL DEFAULT '',
                        banner_url TEXT NOT NULL DEFAULT '',
                        logo_url TEXT NOT NULL DEFAULT '',
                        is_enabled INTEGER NOT NULL DEFAULT 1 CHECK (is_enabled IN (0, 1))
                    )"""
                )
                db.execute(
                    """INSERT INTO shops_replacement
                       (id, owner_id, name, mobile_number, description, banner_url, logo_url, is_enabled)
                       SELECT id, owner_id, name, mobile_number, description, banner_url, logo_url, is_enabled
                       FROM shops"""
                )
                db.execute("DROP TABLE shops")
                db.execute("ALTER TABLE shops_replacement RENAME TO shops")
                db.commit()
                db.execute("PRAGMA foreign_keys = ON")
                break

    @app.teardown_appcontext
    def close_db(_error=None):
        db = g.pop("db", None)
        if db is not None:
            db.close()

    with app.app_context():
        init_db()

    @app.before_request
    def load_user_and_check_csrf():
        user_id = session.get("user_id")
        g.user = get_db().execute(
            "SELECT id, name, email, role, is_enabled FROM users WHERE id = ?",
            (user_id,),
        ).fetchone() if user_id is not None else None
        if g.user is not None and not g.user["is_enabled"]:
            session.clear()
            g.user = None
            flash("Your account has been disabled.", "error")
            return redirect(url_for("login"))
        if request.method == "POST":
            submitted = request.form.get("csrf_token", "")
            expected = session.get("csrf_token", "")
            if not expected or not secrets.compare_digest(submitted, expected):
                abort(400, description="Invalid form token. Please reload and try again.")

    @app.context_processor
    def template_values():
        if "csrf_token" not in session:
            session["csrf_token"] = secrets.token_urlsafe(32)
        cart_count = 0
        if g.user:
            cart_count = get_db().execute(
                "SELECT COALESCE(SUM(quantity), 0) FROM cart_items WHERE user_id = ?",
                (g.user["id"],),
            ).fetchone()[0]
        return {
            "csrf_token": session["csrf_token"],
            "categories": CATEGORIES,
            "cart_count": cart_count,
        }

    @app.route("/uploads/<filename>")
    def uploaded_image(filename):
        return send_from_directory(app.config["UPLOAD_FOLDER"], filename)

    def roles_required(*roles):
        def decorate(view):
            @wraps(view)
            def wrapped(*args, **kwargs):
                if g.user is None:
                    return redirect(url_for("login"))
                if g.user["role"] not in roles:
                    abort(403)
                return view(*args, **kwargs)

            return wrapped

        return decorate

    def role_home(user):
        if user["role"] == "admin":
            return url_for("admin_dashboard")
        if user["role"] == "driver":
            return url_for("driver_dashboard")
        return url_for("marketplace")

    def product_pagination(total, requested_page, endpoint, page_param):
        try:
            page = int(requested_page)
        except (TypeError, ValueError):
            page = 1
        page_count = max(1, (total + PRODUCTS_PER_PAGE - 1) // PRODUCTS_PER_PAGE)
        page = min(max(page, 1), page_count)
        query_args = request.args.to_dict()
        result = {
            "page": page,
            "pages": page_count,
            "total": total,
            "previous_url": None,
            "next_url": None,
        }
        if page > 1:
            query_args[page_param] = str(page - 1)
            result["previous_url"] = url_for(endpoint, **query_args)
        if page < page_count:
            query_args[page_param] = str(page + 1)
            result["next_url"] = url_for(endpoint, **query_args)
        return result

    def flash_errors(errors):
        for error in errors:
            flash(error, "error")

    def get_shop_for_actor(shop_id):
        shop = get_db().execute("SELECT * FROM shops WHERE id = ?", (shop_id,)).fetchone()
        if shop is None or (
            g.user["role"] in ("vendor", "shop") and shop["owner_id"] != g.user["id"]
        ):
            abort(404)
        return shop

    def get_product_for_actor(product_id):
        product = get_db().execute(
            """SELECT p.*, s.owner_id, s.name AS shop_name
               FROM products p JOIN shops s ON s.id = p.shop_id
               WHERE p.id = ?""",
            (product_id,),
        ).fetchone()
        if product is None or (
            g.user["role"] in ("vendor", "shop") and product["owner_id"] != g.user["id"]
        ):
            abort(404)
        return product

    def shop_owner_options():
        return get_db().execute(
            "SELECT id, name, email FROM users WHERE role IN ('vendor', 'shop') ORDER BY name"
        ).fetchall()

    def enabled_admin_count():
        return get_db().execute(
            "SELECT COUNT(*) FROM users WHERE role = 'admin' AND is_enabled = 1"
        ).fetchone()[0]

    def release_driver_orders(driver_id):
        get_db().execute(
            """UPDATE orders
               SET assigned_driver_id = NULL, delivery_status = 'pending'
               WHERE assigned_driver_id = ?
                 AND delivery_status IN ('assigned', 'out_for_delivery')""",
            (driver_id,),
        )

    def assign_next_driver(db, exclude_driver_id=None):
        query = """SELECT id FROM users
                   WHERE role = 'driver' AND is_enabled = 1"""
        params = []
        if exclude_driver_id is not None:
            query += " AND id != ?"
            params.append(exclude_driver_id)
        drivers = db.execute(
            query + " ORDER BY id",
            params,
        ).fetchall()
        if not drivers:
            return None
        last_driver = db.execute(
            "SELECT last_driver_id FROM driver_assignment_state WHERE id = 1"
        ).fetchone()
        last_driver_id = last_driver["last_driver_id"] if last_driver else None
        next_driver_id = next(
            (driver["id"] for driver in drivers if driver["id"] > (last_driver_id or 0)),
            drivers[0]["id"],
        )
        db.execute(
            "UPDATE driver_assignment_state SET last_driver_id = ? WHERE id = 1",
            (next_driver_id,),
        )
        return next_driver_id

    def save_image_upload(upload, label):
        if upload is None or not upload.filename:
            return None, None

        extension = os.path.splitext(secure_filename(upload.filename))[1].lower()
        content = upload.stream.read(MAX_IMAGE_SIZE + 1)
        if len(content) > MAX_IMAGE_SIZE:
            return None, "%s must be 5 MB or smaller." % label

        signatures = {
            ".jpg": content.startswith(b"\xff\xd8\xff"),
            ".jpeg": content.startswith(b"\xff\xd8\xff"),
            ".png": content.startswith(b"\x89PNG\r\n\x1a\n"),
            ".gif": content.startswith((b"GIF87a", b"GIF89a")),
            ".webp": content[:4] == b"RIFF" and content[8:12] == b"WEBP",
        }
        if extension not in signatures or not signatures[extension]:
            return None, "Upload a valid JPG, PNG, GIF, or WEBP image for the %s." % label.lower()

        filename = secrets.token_hex(16) + extension
        os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
        with open(os.path.join(app.config["UPLOAD_FOLDER"], filename), "wb") as image_file:
            image_file.write(content)
        return url_for("uploaded_image", filename=filename), None

    def remove_uploaded_image(image_url):
        prefix = "/uploads/"
        if not image_url.startswith(prefix):
            return
        filename = image_url[len(prefix):]
        if not filename or secure_filename(filename) != filename:
            return
        path = os.path.join(app.config["UPLOAD_FOLDER"], filename)
        if os.path.isfile(path):
            os.remove(path)

    def owner_id_from_form(form):
        raw_owner_id = form.get("owner_id", "").strip()
        if not raw_owner_id:
            return None, None
        try:
            owner_id = int(raw_owner_id)
        except ValueError:
            return None, "Choose a valid shop owner."
        owner = get_db().execute(
            "SELECT id FROM users WHERE id = ? AND role IN ('vendor', 'shop')", (owner_id,)
        ).fetchone()
        if owner is None:
            return None, "Choose a valid shop owner."
        return owner_id, None

    @app.route("/")
    def index():
        if g.user is None:
            return redirect(url_for("login"))
        return redirect(role_home(g.user))

    @app.route("/signup", methods=("GET", "POST"))
    def signup():
        if g.user:
            return redirect(role_home(g.user))
        values = {"name": "", "email": "", "role": "user"}
        if request.method == "POST":
            values = {
                "name": request.form.get("name", "").strip(),
                "email": request.form.get("email", "").strip().lower(),
                "role": request.form.get("role", "user"),
            }
            password = request.form.get("password", "")
            confirmation = request.form.get("confirm_password", "")
            errors = []
            if not values["name"] or len(values["name"]) > 80:
                errors.append("Name must be between 1 and 80 characters.")
            if len(values["email"]) > 254 or not EMAIL_PATTERN.fullmatch(values["email"]):
                errors.append("Enter a valid email address.")
            if values["role"] not in ROLES:
                errors.append("Choose a valid account type.")
            if len(password) < 8 or not any(c.isalpha() for c in password) or not any(
                c.isdigit() for c in password
            ):
                errors.append("Password must be at least 8 characters and include a letter and a number.")
            if password != confirmation:
                errors.append("Passwords do not match.")

            db = get_db()
            if not errors and db.execute(
                "SELECT id FROM users WHERE email = ?", (values["email"],)
            ).fetchone():
                errors.append("An account with that email already exists.")
            if not errors:
                cursor = db.execute(
                    "INSERT INTO users (name, email, password_hash, role) VALUES (?, ?, ?, ?)",
                    (
                        values["name"],
                        values["email"],
                        generate_password_hash(password),
                        values["role"],
                    ),
                )
                db.commit()
                session.clear()
                session["user_id"] = cursor.lastrowid
                return redirect(url_for("marketplace"))
            flash_errors(errors)
        return render_template("signup.html", values=values)

    @app.route("/login", methods=("GET", "POST"))
    def login():
        if g.user:
            return redirect(role_home(g.user))
        if request.method == "POST":
            email = request.form.get("email", "").strip().lower()
            password = request.form.get("password", "")
            user = get_db().execute(
                "SELECT * FROM users WHERE email = ?", (email,)
            ).fetchone()
            if user is None or not check_password_hash(user["password_hash"], password):
                flash("Email or password is incorrect.", "error")
            elif not user["is_enabled"]:
                flash("Your account has been disabled.", "error")
            else:
                session.clear()
                session["user_id"] = user["id"]
                return redirect(role_home(user))
        return render_template("login.html")

    @app.route("/logout", methods=("POST",))
    @roles_required("user", "vendor", "admin", "shop", "driver")
    def logout():
        session.clear()
        return redirect(url_for("login"))

    @app.route("/marketplace")
    @roles_required("user", "vendor", "admin", "shop")
    def marketplace():
        db = get_db()
        shops = db.execute(
            """SELECT s.*, u.name AS vendor_name
               FROM shops s LEFT JOIN users u ON u.id = s.owner_id
               WHERE s.is_enabled = 1
               ORDER BY s.name"""
        ).fetchall()
        products = db.execute(
            """SELECT p.*, s.name AS shop_name, s.banner_url AS shop_banner
               FROM products p JOIN shops s ON s.id = p.shop_id
               WHERE s.is_enabled = 1
               ORDER BY p.created_at DESC, p.id DESC"""
        ).fetchall()
        return render_template("catalog.html", shops=shops, products=products)

    @app.route("/shops/<int:shop_id>")
    @roles_required("user", "vendor", "shop", "admin")
    def shop_detail(shop_id):
        db = get_db()
        shop = db.execute(
            """SELECT s.*, u.name AS vendor_name
               FROM shops s LEFT JOIN users u ON u.id = s.owner_id
               WHERE s.id = ?""",
            (shop_id,),
        ).fetchone()
        if shop is None:
            abort(404)
        if not shop["is_enabled"] and g.user["role"] != "admin":
            abort(404)
        products = db.execute(
            """SELECT * FROM products
               WHERE shop_id = ?
               ORDER BY created_at DESC, id DESC""",
            (shop_id,),
        ).fetchall()
        return render_template("shop_detail.html", shop=shop, products=products)

    @app.route("/products/<int:product_id>")
    @roles_required("user", "vendor", "admin", "shop")
    def product_detail(product_id):
        product = get_db().execute(
            """SELECT p.*, s.name AS shop_name, s.description AS shop_description,
                      s.banner_url AS shop_banner, s.logo_url AS shop_logo,
                      s.mobile_number AS shop_mobile_number,
                      s.owner_id, s.is_enabled, u.name AS vendor_name
               FROM products p
               JOIN shops s ON s.id = p.shop_id
               LEFT JOIN users u ON u.id = s.owner_id
               WHERE p.id = ?""",
            (product_id,),
        ).fetchone()
        if product is None or (
            not product["is_enabled"] and g.user["role"] != "admin"
        ):
            abort(404)
        return render_template("product_detail.html", product=product)

    @app.route("/cart")
    @roles_required("user", "vendor", "admin", "shop")
    def cart_page():
        items = get_db().execute(
            """SELECT ci.product_id, ci.quantity, p.name, p.price_cents, p.image_url,
                      p.category, p.is_available, s.is_enabled, s.name AS shop_name
               FROM cart_items ci
               JOIN products p ON p.id = ci.product_id
               JOIN shops s ON s.id = p.shop_id
               WHERE ci.user_id = ?
               ORDER BY p.name""",
            (g.user["id"],),
        ).fetchall()
        total_cents = sum(item["quantity"] * item["price_cents"] for item in items)
        can_checkout = bool(items) and all(
            item["is_available"] and item["is_enabled"] for item in items
        )
        return render_template(
            "cart.html",
            items=items,
            total_cents=total_cents,
            can_checkout=can_checkout,
        )

    @app.route("/cart/checkout", methods=("POST",))
    @roles_required("user", "vendor", "admin", "shop")
    def checkout_cart():
        db = get_db()
        db.execute("BEGIN IMMEDIATE")
        items = db.execute(
            """SELECT p.shop_id, p.name AS product_name, s.name AS shop_name,
                      s.mobile_number AS shop_mobile_number, ci.quantity,
                      p.price_cents, p.is_available, s.is_enabled
               FROM cart_items ci
               JOIN products p ON p.id = ci.product_id
               JOIN shops s ON s.id = p.shop_id
               WHERE ci.user_id = ?
               ORDER BY p.name""",
            (g.user["id"],),
        ).fetchall()
        if not items:
            db.rollback()
            flash("Your cart is empty.", "error")
            return redirect(url_for("cart_page"))
        if any(not item["is_available"] or not item["is_enabled"] for item in items):
            db.rollback()
            flash("Remove unavailable items before placing your order.", "error")
            return redirect(url_for("cart_page"))

        total_cents = sum(item["quantity"] * item["price_cents"] for item in items)
        order_cursor = db.execute(
            """INSERT INTO orders (user_id, customer_name, customer_email, total_cents)
               VALUES (?, ?, ?, ?)""",
            (g.user["id"], g.user["name"], g.user["email"], total_cents),
        )
        order_id = order_cursor.lastrowid
        driver_id = assign_next_driver(db)
        if driver_id is not None:
            db.execute(
                """UPDATE orders
                   SET assigned_driver_id = ?, delivery_status = 'assigned'
                   WHERE id = ?""",
                (driver_id, order_id),
            )
        db.executemany(
            """INSERT INTO order_items
               (order_id, shop_id, product_name, shop_name, shop_mobile_number,
                quantity, unit_price_cents)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            [
                (
                    order_id,
                    item["shop_id"],
                    item["product_name"],
                    item["shop_name"],
                    item["shop_mobile_number"],
                    item["quantity"],
                    item["price_cents"],
                )
                for item in items
            ],
        )
        db.execute("DELETE FROM cart_items WHERE user_id = ?", (g.user["id"],))
        db.commit()
        flash("Your order has been placed.", "success")
        return redirect(url_for("order_confirmation", order_id=order_id))

    def get_order_for_current_user(order_id):
        order = get_db().execute(
            """SELECT o.*, d.name AS driver_name
               FROM orders o LEFT JOIN users d ON d.id = o.assigned_driver_id
               WHERE o.id = ? AND o.user_id = ?""",
            (order_id, g.user["id"]),
        ).fetchone()
        if order is None:
            abort(404)
        items = get_db().execute(
            "SELECT * FROM order_items WHERE order_id = ? ORDER BY id",
            (order_id,),
        ).fetchall()
        return order, items

    @app.route("/orders/<int:order_id>")
    @roles_required("user", "vendor", "admin", "shop")
    def order_confirmation(order_id):
        order, items = get_order_for_current_user(order_id)
        return render_template(
            "order_confirmation.html",
            order=order,
            items=items,
            delivery_status_labels=DELIVERY_STATUS_LABELS,
        )

    @app.route("/orders/<int:order_id>/invoice.pdf")
    @roles_required("user", "vendor", "admin", "shop")
    def download_invoice(order_id):
        order, items = get_order_for_current_user(order_id)
        invoice_number = "ML-%06d" % order["id"]
        styles = getSampleStyleSheet()
        title_style = ParagraphStyle("InvoiceTitle", parent=styles["Title"], alignment=0)
        body_style = ParagraphStyle("InvoiceBody", parent=styles["BodyText"], fontSize=9)
        header_style = ParagraphStyle(
            "InvoiceHeader",
            parent=body_style,
            textColor=colors.white,
            fontName="Helvetica-Bold",
        )
        rows = [[
            Paragraph("Product", header_style),
            Paragraph("Shop", header_style),
            Paragraph("Qty", header_style),
            Paragraph("Unit price", header_style),
            Paragraph("Line total", header_style),
        ]]
        for item in items:
            shop_cell = escape(item["shop_name"])
            if item["shop_mobile_number"]:
                shop_cell += "<br/>Contact: %s" % escape(item["shop_mobile_number"])
            rows.append([
                Paragraph(escape(item["product_name"]), body_style),
                Paragraph(shop_cell, body_style),
                str(item["quantity"]),
                "$%.2f" % (item["unit_price_cents"] / 100),
                "$%.2f" % (item["quantity"] * item["unit_price_cents"] / 100),
            ])
        rows.append(["", "", "", Paragraph("<b>Total</b>", body_style),
                     Paragraph("<b>$%.2f</b>" % (order["total_cents"] / 100), body_style)])

        pdf_buffer = BytesIO()
        document = SimpleDocTemplate(
            pdf_buffer,
            pagesize=landscape(A4),
            rightMargin=36,
            leftMargin=36,
            topMargin=36,
            bottomMargin=36,
            pageCompression=0,
            title="Invoice %s" % invoice_number,
        )
        content = [
            Paragraph("Invoice %s" % invoice_number, title_style),
            Spacer(1, 12),
            Paragraph("Customer: %s (%s)" % (
                escape(order["customer_name"]),
                escape(order["customer_email"]),
            ), body_style),
            Paragraph("Order date: %s" % escape(order["created_at"]), body_style),
            Spacer(1, 18),
        ]
        table = Table(rows, colWidths=(250, 180, 55, 100, 100), repeatRows=1)
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#243f35")),
            ("ROWBACKGROUNDS", (0, 1), (-1, -2), (
                colors.white,
                colors.HexColor("#f4f5f0"),
            )),
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#dce1d8")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 8),
            ("RIGHTPADDING", (0, 0), (-1, -1), 8),
            ("TOPPADDING", (0, 0), (-1, -1), 7),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ]))
        content.append(table)
        document.build(content)
        pdf_buffer.seek(0)
        return send_file(
            pdf_buffer,
            mimetype="application/pdf",
            as_attachment=True,
            download_name="invoice-%s.pdf" % invoice_number,
        )

    @app.route("/cart/add/<int:product_id>", methods=("POST",))
    @roles_required("user", "vendor", "admin", "shop")
    def add_to_cart(product_id):
        try:
            quantity = int(request.form.get("quantity", "1"))
        except ValueError:
            quantity = 0
        if not 1 <= quantity <= 99:
            flash("Choose a quantity from 1 to 99.", "error")
            return redirect(url_for("product_detail", product_id=product_id))

        db = get_db()
        product = db.execute(
            """SELECT p.id, p.is_available, s.is_enabled
               FROM products p JOIN shops s ON s.id = p.shop_id
               WHERE p.id = ?""",
            (product_id,),
        ).fetchone()
        if product is None:
            abort(404)
        if not product["is_enabled"]:
            flash("This shop is currently unavailable.", "error")
            return redirect(url_for("marketplace"))
        if not product["is_available"]:
            flash("This product is currently unavailable.", "error")
            return redirect(url_for("product_detail", product_id=product_id))
        item = db.execute(
            "SELECT quantity FROM cart_items WHERE user_id = ? AND product_id = ?",
            (g.user["id"], product_id),
        ).fetchone()
        if item:
            new_quantity = item["quantity"] + quantity
            if new_quantity > 99:
                flash("A cart item cannot exceed 99.", "error")
                return redirect(url_for("product_detail", product_id=product_id))
            db.execute(
                "UPDATE cart_items SET quantity = ? WHERE user_id = ? AND product_id = ?",
                (new_quantity, g.user["id"], product_id),
            )
        else:
            db.execute(
                "INSERT INTO cart_items (user_id, product_id, quantity) VALUES (?, ?, ?)",
                (g.user["id"], product_id, quantity),
            )
        db.commit()
        flash("Added to your cart.", "success")
        return redirect(url_for("product_detail", product_id=product_id))

    @app.route("/cart/<int:product_id>/update", methods=("POST",))
    @roles_required("user", "vendor", "admin", "shop")
    def update_cart_item(product_id):
        try:
            quantity = int(request.form.get("quantity", "0"))
        except ValueError:
            quantity = 0
        if not 1 <= quantity <= 99:
            flash("Choose a quantity from 1 to 99.", "error")
            return redirect(url_for("cart_page"))
        product = get_db().execute(
            """SELECT p.is_available, s.is_enabled
               FROM products p JOIN shops s ON s.id = p.shop_id
               WHERE p.id = ?""",
            (product_id,),
        ).fetchone()
        if product is None:
            abort(404)
        if not product["is_enabled"]:
            flash("This shop is currently unavailable.", "error")
            return redirect(url_for("cart_page"))
        if not product["is_available"]:
            flash("This product is currently unavailable.", "error")
            return redirect(url_for("cart_page"))
        cursor = get_db().execute(
            "UPDATE cart_items SET quantity = ? WHERE user_id = ? AND product_id = ?",
            (quantity, g.user["id"], product_id),
        )
        if cursor.rowcount == 0:
            abort(404)
        get_db().commit()
        flash("Cart updated.", "success")
        return redirect(url_for("cart_page"))

    @app.route("/cart/<int:product_id>/remove", methods=("POST",))
    @roles_required("user", "vendor", "admin", "shop")
    def remove_cart_item(product_id):
        cursor = get_db().execute(
            "DELETE FROM cart_items WHERE user_id = ? AND product_id = ?",
            (g.user["id"], product_id),
        )
        if cursor.rowcount == 0:
            abort(404)
        get_db().commit()
        flash("Item removed from your cart.", "success")
        return redirect(url_for("cart_page"))

    @app.route("/vendor")
    @roles_required("vendor", "shop")
    def vendor_dashboard():
        db = get_db()
        shops = db.execute(
            "SELECT * FROM shops WHERE owner_id = ? ORDER BY id DESC",
            (g.user["id"],),
        ).fetchall()
        products_by_shop = {}
        for shop in shops:
            page_param = "shop_%s_page" % shop["id"]
            total = db.execute(
                "SELECT COUNT(*) FROM products WHERE shop_id = ?", (shop["id"],)
            ).fetchone()[0]
            pagination = product_pagination(
                total,
                request.args.get(page_param, 1),
                "vendor_dashboard",
                page_param,
            )
            products = db.execute(
                """SELECT * FROM products WHERE shop_id = ?
                   ORDER BY id DESC LIMIT ? OFFSET ?""",
                (shop["id"], PRODUCTS_PER_PAGE, (pagination["page"] - 1) * PRODUCTS_PER_PAGE),
            ).fetchall()
            products_by_shop[shop["id"]] = {
                "products": products,
                "pagination": pagination,
            }
        return render_template(
            "vendor_dashboard.html",
            shops=shops,
            products_by_shop=products_by_shop,
        )

    @app.route("/vendor/shop/new", methods=("GET", "POST"))
    @roles_required("vendor", "shop")
    def vendor_new_shop():
        db = get_db()
        values = {
            "name": "",
            "mobile_number": "",
            "description": "",
            "banner_url": "",
            "logo_url": "",
        }
        if request.method == "POST":
            values, errors = validate_shop_form(request.form)
            logo_upload = request.files.get("logo_file")
            has_logo_upload = logo_upload is not None and bool(logo_upload.filename)
            if not errors and has_logo_upload:
                uploaded_url, upload_error = save_image_upload(logo_upload, "shop logo")
                if upload_error:
                    errors.append(upload_error)
                else:
                    values["logo_url"] = uploaded_url
            if not errors:
                db.execute(
                    """INSERT INTO shops
                       (owner_id, name, mobile_number, description, banner_url, logo_url)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (
                        g.user["id"],
                        values["name"],
                        values["mobile_number"],
                        values["description"],
                        values["banner_url"],
                        values["logo_url"],
                    ),
                )
                db.commit()
                flash("Your shop is ready.", "success")
                return redirect(url_for("vendor_dashboard"))
            flash_errors(errors)
        return render_template(
            "shop_form.html",
            values=values,
            title="Create your shop",
            action_url=url_for("vendor_new_shop"),
            admin_mode=False,
            vendors=[],
        )

    @app.route("/admin/shops/new", methods=("GET", "POST"))
    @roles_required("admin")
    def admin_new_shop():
        values = {
            "name": "",
            "mobile_number": "",
            "description": "",
            "banner_url": "",
            "logo_url": "",
            "owner_id": "",
        }
        if request.method == "POST":
            values, errors = validate_shop_form(request.form)
            logo_upload = request.files.get("logo_file")
            has_logo_upload = logo_upload is not None and bool(logo_upload.filename)
            owner_id, owner_error = owner_id_from_form(request.form)
            values["owner_id"] = request.form.get("owner_id", "")
            if owner_error:
                errors.append(owner_error)
            if not errors and has_logo_upload:
                uploaded_url, upload_error = save_image_upload(logo_upload, "shop logo")
                if upload_error:
                    errors.append(upload_error)
                else:
                    values["logo_url"] = uploaded_url
            if not errors:
                get_db().execute(
                    """INSERT INTO shops
                       (owner_id, name, mobile_number, description, banner_url, logo_url)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (
                        owner_id,
                        values["name"],
                        values["mobile_number"],
                        values["description"],
                        values["banner_url"],
                        values["logo_url"],
                    ),
                )
                get_db().commit()
                flash("Shop created.", "success")
                return redirect(url_for("admin_shops"))
            flash_errors(errors)
        return render_template(
            "shop_form.html",
            values=values,
            title="Add a shop",
            action_url=url_for("admin_new_shop"),
            admin_mode=True,
            vendors=shop_owner_options(),
        )

    @app.route("/shops/<int:shop_id>/edit", methods=("GET", "POST"))
    @roles_required("vendor", "shop", "admin")
    def edit_shop(shop_id):
        shop = get_shop_for_actor(shop_id)
        values = dict(shop)
        if values["logo_url"].startswith("/uploads/"):
            values["logo_url"] = ""
        current_logo_url = shop["logo_url"]
        remove_logo = False
        if request.method == "POST":
            values, errors = validate_shop_form(request.form)
            logo_upload = request.files.get("logo_file")
            has_logo_upload = logo_upload is not None and bool(logo_upload.filename)
            remove_logo = request.form.get("remove_logo") == "1"
            if g.user["role"] == "admin":
                owner_id, owner_error = owner_id_from_form(request.form)
                values["owner_id"] = request.form.get("owner_id", "")
                if owner_error:
                    errors.append(owner_error)
            else:
                owner_id = shop["owner_id"]
            logo_url = shop["logo_url"]
            if remove_logo:
                logo_url = ""
            if values["logo_url"] and not remove_logo:
                logo_url = values["logo_url"]
            if not errors and has_logo_upload:
                uploaded_url, upload_error = save_image_upload(logo_upload, "shop logo")
                if upload_error:
                    errors.append(upload_error)
                else:
                    logo_url = uploaded_url
            if not errors:
                get_db().execute(
                    """UPDATE shops
                       SET owner_id = ?, name = ?, mobile_number = ?, description = ?,
                           banner_url = ?, logo_url = ?
                       WHERE id = ?""",
                    (
                        owner_id,
                        values["name"],
                        values["mobile_number"],
                        values["description"],
                        values["banner_url"],
                        logo_url,
                        shop_id,
                    ),
                )
                get_db().commit()
                if logo_url != shop["logo_url"]:
                    remove_uploaded_image(shop["logo_url"])
                flash("Shop updated.", "success")
                destination = "admin_shops" if g.user["role"] == "admin" else "vendor_dashboard"
                return redirect(url_for(destination))
            flash_errors(errors)
        return render_template(
            "shop_form.html",
            values=values,
            title="Edit shop",
            action_url=url_for("edit_shop", shop_id=shop_id),
            admin_mode=g.user["role"] == "admin",
            vendors=shop_owner_options(),
            current_logo_url=current_logo_url,
            remove_logo=remove_logo,
        )

    @app.route("/shops/<int:shop_id>/delete", methods=("POST",))
    @roles_required("vendor", "shop", "admin")
    def delete_shop(shop_id):
        shop = get_shop_for_actor(shop_id)
        db = get_db()
        image_urls = db.execute(
            "SELECT image_url FROM products WHERE shop_id = ?", (shop_id,)
        ).fetchall()
        db.execute("DELETE FROM shops WHERE id = ?", (shop_id,))
        db.commit()
        remove_uploaded_image(shop["logo_url"])
        for row in image_urls:
            remove_uploaded_image(row["image_url"])
        flash("Shop and its products deleted.", "success")
        destination = "admin_shops" if g.user["role"] == "admin" else "vendor_dashboard"
        return redirect(url_for(destination))

    @app.route("/products/new", methods=("GET", "POST"))
    @roles_required("vendor", "shop", "admin")
    def new_product():
        values = {
            "name": "",
            "description": "",
            "category": "Other",
            "price": "",
            "image_url": "",
            "shop_id": "",
            "is_available": "1",
        }
        db = get_db()
        if g.user["role"] in ("vendor", "shop"):
            shops = db.execute(
                "SELECT id, name FROM shops WHERE owner_id = ? ORDER BY name",
                (g.user["id"],),
            ).fetchall()
            if not shops:
                flash("Create your shop before adding products.", "error")
                return redirect(url_for("vendor_dashboard"))
            try:
                selected_shop_id = int(request.args.get("shop_id", ""))
            except ValueError:
                selected_shop_id = 0
            if not any(shop["id"] == selected_shop_id for shop in shops):
                selected_shop_id = shops[0]["id"]
            values["shop_id"] = str(selected_shop_id)
        else:
            shops = db.execute("SELECT id, name FROM shops ORDER BY name").fetchall()

        if request.method == "POST":
            values, errors = validate_product_form(request.form)
            values["shop_id"] = request.form.get("shop_id", "")
            image_upload = request.files.get("image_file")
            has_upload = image_upload is not None and bool(image_upload.filename)
            if g.user["role"] in ("vendor", "shop"):
                try:
                    shop_id = int(values["shop_id"])
                except ValueError:
                    shop_id = 0
                if not any(shop["id"] == shop_id for shop in shops):
                    errors.append("Choose one of your shops.")
            else:
                try:
                    shop_id = int(request.form.get("shop_id", ""))
                except ValueError:
                    shop_id = 0
                if not any(shop["id"] == shop_id for shop in shops):
                    errors.append("Choose a valid shop.")
            if not errors and has_upload:
                uploaded_url, upload_error = save_image_upload(image_upload, "product image")
                if upload_error:
                    errors.append(upload_error)
                else:
                    values["image_url"] = uploaded_url
            if not errors:
                db.execute(
                    """INSERT INTO products
                       (shop_id, name, description, category, price_cents, image_url, is_available)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (
                        shop_id,
                        values["name"],
                        values["description"],
                        values["category"],
                        values["price_cents"],
                        values["image_url"],
                        values["is_available"],
                    ),
                )
                db.commit()
                flash("Product added.", "success")
                destination = "admin_products" if g.user["role"] == "admin" else "vendor_dashboard"
                return redirect(url_for(destination))
            flash_errors(errors)

        return render_template(
            "product_form.html",
            values=values,
            title="Add a product",
            action_url=url_for("new_product"),
            admin_mode=g.user["role"] == "admin",
            shops=shops,
        )

    @app.route("/products/<int:product_id>/edit", methods=("GET", "POST"))
    @roles_required("vendor", "shop", "admin")
    def edit_product(product_id):
        product = get_product_for_actor(product_id)
        db = get_db()
        shops = (
            db.execute("SELECT id, name FROM shops ORDER BY name").fetchall()
            if g.user["role"] == "admin"
            else db.execute(
                "SELECT id, name FROM shops WHERE owner_id = ? ORDER BY name",
                (g.user["id"],),
            ).fetchall()
        )
        values = {
            "name": product["name"],
            "description": product["description"],
            "category": product["category"],
            "price": "%.2f" % (product["price_cents"] / 100),
            "image_url": "" if product["image_url"].startswith("/uploads/") else product["image_url"],
            "shop_id": str(product["shop_id"]),
            "is_available": str(product["is_available"]),
        }
        current_image_url = product["image_url"]
        remove_image = False
        if request.method == "POST":
            values, errors = validate_product_form(
                request.form, default_is_available=product["is_available"]
            )
            values["shop_id"] = request.form.get("shop_id", str(product["shop_id"]))
            image_upload = request.files.get("image_file")
            has_upload = image_upload is not None and bool(image_upload.filename)
            remove_image = request.form.get("remove_image") == "1"
            if g.user["role"] == "admin":
                try:
                    shop_id = int(values["shop_id"])
                except ValueError:
                    shop_id = 0
                if not any(shop["id"] == shop_id for shop in shops):
                    errors.append("Choose a valid shop.")
            else:
                try:
                    shop_id = int(values["shop_id"])
                except ValueError:
                    shop_id = 0
                if not any(shop["id"] == shop_id for shop in shops):
                    errors.append("Choose one of your shops.")
            image_url = product["image_url"]
            if remove_image:
                image_url = ""
            if values["image_url"] and not remove_image:
                image_url = values["image_url"]
            if not errors and has_upload:
                uploaded_url, upload_error = save_image_upload(image_upload, "product image")
                if upload_error:
                    errors.append(upload_error)
                else:
                    image_url = uploaded_url
            if not errors:
                db.execute(
                    """UPDATE products
                       SET shop_id = ?, name = ?, description = ?, category = ?,
                           price_cents = ?, image_url = ?, is_available = ?
                       WHERE id = ?""",
                    (
                        shop_id,
                        values["name"],
                        values["description"],
                        values["category"],
                        values["price_cents"],
                        image_url,
                        values["is_available"],
                        product_id,
                    ),
                )
                db.commit()
                if image_url != product["image_url"]:
                    remove_uploaded_image(product["image_url"])
                flash("Product updated.", "success")
                destination = "admin_products" if g.user["role"] == "admin" else "vendor_dashboard"
                return redirect(url_for(destination))
            flash_errors(errors)
        return render_template(
            "product_form.html",
            values=values,
            title="Edit product",
            action_url=url_for("edit_product", product_id=product_id),
            admin_mode=g.user["role"] == "admin",
            shops=shops,
            current_image_url=current_image_url,
            remove_image=remove_image,
        )

    @app.route("/products/<int:product_id>/delete", methods=("POST",))
    @roles_required("vendor", "shop", "admin")
    def delete_product(product_id):
        product = get_product_for_actor(product_id)
        get_db().execute("DELETE FROM products WHERE id = ?", (product_id,))
        get_db().commit()
        remove_uploaded_image(product["image_url"])
        flash("Product deleted.", "success")
        destination = "admin_products" if g.user["role"] == "admin" else "vendor_dashboard"
        return redirect(url_for(destination))

    @app.route("/admin")
    @roles_required("admin")
    def admin_dashboard():
        db = get_db()
        counts = {
            "shops": db.execute("SELECT COUNT(*) FROM shops").fetchone()[0],
            "users": db.execute("SELECT COUNT(*) FROM users").fetchone()[0],
            "products": db.execute("SELECT COUNT(*) FROM products").fetchone()[0],
            "drivers": db.execute(
                "SELECT COUNT(*) FROM users WHERE role = 'driver'"
            ).fetchone()[0],
        }
        return render_template("admin_dashboard.html", counts=counts)

    @app.route("/driver")
    @roles_required("driver")
    def driver_dashboard():
        db = get_db()
        delivery_counts = db.execute(
            """SELECT
                   SUM(CASE WHEN delivery_status IN ('assigned', 'out_for_delivery')
                            THEN 1 ELSE 0 END) AS active_orders,
                   SUM(CASE WHEN delivery_status = 'delivered'
                            THEN 1 ELSE 0 END) AS completed_orders,
                   COALESCE(SUM(driver_coin_reward), 0) AS coins_earned
               FROM orders WHERE assigned_driver_id = ?""",
            (g.user["id"],),
        ).fetchone()
        coin_balance = db.execute(
            "SELECT driver_coin_balance FROM users WHERE id = ?",
            (g.user["id"],),
        ).fetchone()["driver_coin_balance"]
        return render_template(
            "driver_dashboard.html",
            order_count=delivery_counts["active_orders"] or 0,
            completed_order_count=delivery_counts["completed_orders"] or 0,
            coins_earned=delivery_counts["coins_earned"],
            coin_balance=coin_balance,
        )

    @app.route("/driver/orders")
    @roles_required("driver")
    def driver_orders():
        return render_template(
            "driver_orders.html",
            orders=load_delivery_orders(assigned_driver_id=g.user["id"]),
            delivery_status_labels=DELIVERY_STATUS_LABELS,
        )

    @app.route("/driver/profile", methods=("GET", "POST"))
    @roles_required("driver")
    def driver_profile():
        db = get_db()
        values = {"name": g.user["name"], "email": g.user["email"]}
        if request.method == "POST":
            values = {
                "name": request.form.get("name", "").strip(),
                "email": request.form.get("email", "").strip().lower(),
            }
            password = request.form.get("new_password", "")
            confirmation = request.form.get("confirm_password", "")
            errors = []
            if not values["name"] or len(values["name"]) > 80:
                errors.append("Name must be between 1 and 80 characters.")
            if len(values["email"]) > 254 or not EMAIL_PATTERN.fullmatch(values["email"]):
                errors.append("Enter a valid email address.")
            if password and (
                len(password) < 8
                or not any(character.isalpha() for character in password)
                or not any(character.isdigit() for character in password)
            ):
                errors.append(
                    "Password must be at least 8 characters and include a letter and a number."
                )
            if password != confirmation:
                errors.append("Passwords do not match.")
            if not errors and db.execute(
                "SELECT id FROM users WHERE lower(email) = ? AND id != ?",
                (values["email"], g.user["id"]),
            ).fetchone():
                errors.append("An account with that email already exists.")

            if not errors:
                if password:
                    db.execute(
                        """UPDATE users SET name = ?, email = ?, password_hash = ?
                           WHERE id = ?""",
                        (
                            values["name"],
                            values["email"],
                            generate_password_hash(password),
                            g.user["id"],
                        ),
                    )
                else:
                    db.execute(
                        "UPDATE users SET name = ?, email = ? WHERE id = ?",
                        (values["name"], values["email"], g.user["id"]),
                    )
                db.commit()
                flash("Profile updated.", "success")
                return redirect(url_for("driver_profile"))
            flash_errors(errors)

        coin_balance = db.execute(
            "SELECT driver_coin_balance FROM users WHERE id = ?",
            (g.user["id"],),
        ).fetchone()["driver_coin_balance"]
        return render_template(
            "driver_profile.html",
            values=values,
            coin_balance=coin_balance,
        )

    def load_delivery_orders(owner_id=None, assigned_driver_id=None):
        db = get_db()
        conditions = []
        params = []
        if owner_id is not None:
            conditions.append(
                """EXISTS (
                    SELECT 1 FROM order_items owned_item
                    JOIN shops owned_shop ON owned_shop.id = owned_item.shop_id
                    WHERE owned_item.order_id = o.id AND owned_shop.owner_id = ?
                )"""
            )
            params.append(owner_id)
        if assigned_driver_id is not None:
            conditions.append("o.assigned_driver_id = ?")
            params.append(assigned_driver_id)
        where_clause = " WHERE " + " AND ".join(conditions) if conditions else ""
        rows = db.execute(
            """SELECT o.*, d.name AS driver_name
               FROM orders o LEFT JOIN users d ON d.id = o.assigned_driver_id"""
            + where_clause + " ORDER BY o.id DESC",
            params,
        ).fetchall()
        orders = [dict(row) for row in rows]
        for order in orders:
            item_conditions = ["order_id = ?"]
            item_params = [order["id"]]
            if owner_id is not None:
                item_conditions.append(
                    """shop_id IN (
                        SELECT id FROM shops WHERE owner_id = ?
                    )"""
                )
                item_params.append(owner_id)
            order["items"] = db.execute(
                """SELECT product_name, shop_name, quantity
                   FROM order_items WHERE """
                + " AND ".join(item_conditions) + " ORDER BY id",
                item_params,
            ).fetchall()
        return orders

    @app.route("/admin/deliveries")
    @roles_required("admin")
    def admin_deliveries():
        drivers = get_db().execute(
            """SELECT id, name FROM users
               WHERE role = 'driver' AND is_enabled = 1 ORDER BY name"""
        ).fetchall()
        return render_template(
            "delivery_orders.html",
            orders=load_delivery_orders(),
            drivers=drivers,
            delivery_status_labels=DELIVERY_STATUS_LABELS,
            page_title="Manage deliveries",
            page_intro="Assign orders to drivers and monitor delivery status.",
        )

    @app.route("/vendor/deliveries")
    @roles_required("vendor", "shop")
    def vendor_deliveries():
        drivers = get_db().execute(
            """SELECT id, name FROM users
               WHERE role = 'driver' AND is_enabled = 1 ORDER BY name"""
        ).fetchall()
        return render_template(
            "delivery_orders.html",
            orders=load_delivery_orders(owner_id=g.user["id"]),
            drivers=drivers,
            delivery_status_labels=DELIVERY_STATUS_LABELS,
            page_title="Shop deliveries",
            page_intro="Assign orders containing your shop's products to a driver.",
        )

    @app.route("/orders/<int:order_id>/assign-driver", methods=("POST",))
    @roles_required("admin", "vendor", "shop")
    def assign_order_driver(order_id):
        db = get_db()
        db.execute("BEGIN IMMEDIATE")
        order = db.execute(
            """SELECT id, assigned_driver_id, delivery_status
               FROM orders WHERE id = ?""",
            (order_id,),
        ).fetchone()
        if order is None:
            db.rollback()
            abort(404)
        if g.user["role"] != "admin":
            owned_item = db.execute(
                """SELECT 1 FROM order_items oi
                   JOIN shops s ON s.id = oi.shop_id
                   WHERE oi.order_id = ? AND s.owner_id = ? LIMIT 1""",
                (order_id, g.user["id"]),
            ).fetchone()
            if owned_item is None:
                db.rollback()
                abort(404)

        destination = (
            "admin_deliveries" if g.user["role"] == "admin" else "vendor_deliveries"
        )
        if order["delivery_status"] == "delivered":
            db.rollback()
            flash("A delivered order cannot be reassigned.", "error")
            return redirect(url_for(destination))

        raw_driver_id = request.form.get("driver_id", "").strip()
        driver_id = None
        if raw_driver_id:
            try:
                driver_id = int(raw_driver_id)
            except ValueError:
                db.rollback()
                flash("Choose an active driver.", "error")
                return redirect(url_for(destination))
            driver = db.execute(
                """SELECT id FROM users
                   WHERE id = ? AND role = 'driver' AND is_enabled = 1""",
                (driver_id,),
            ).fetchone()
            if driver is None:
                db.rollback()
                flash("Choose an active driver.", "error")
                return redirect(url_for(destination))

        if driver_id is None:
            delivery_status = "pending"
        elif driver_id == order["assigned_driver_id"]:
            delivery_status = order["delivery_status"]
        else:
            delivery_status = "assigned"
        if driver_id is not None:
            db.execute(
                "UPDATE driver_assignment_state SET last_driver_id = ? WHERE id = 1",
                (driver_id,),
            )
        db.execute(
            """UPDATE orders
               SET assigned_driver_id = ?, delivery_status = ? WHERE id = ?""",
            (driver_id, delivery_status, order_id),
        )
        db.commit()
        flash("Driver assignment updated.", "success")
        return redirect(url_for(destination))

    @app.route("/driver/orders/<int:order_id>/status", methods=("POST",))
    @roles_required("driver")
    def update_delivery_status(order_id):
        db = get_db()
        db.execute("BEGIN IMMEDIATE")
        order = db.execute(
            """SELECT delivery_status, total_cents FROM orders
               WHERE id = ? AND assigned_driver_id = ?""",
            (order_id, g.user["id"]),
        ).fetchone()
        if order is None:
            db.rollback()
            abort(404)
        next_status = {
            "assigned": "out_for_delivery",
            "out_for_delivery": "delivered",
        }.get(order["delivery_status"])
        if request.form.get("status") != next_status or next_status is None:
            db.rollback()
            flash("Update the delivery status in order.", "error")
            return redirect(url_for("driver_orders"))
        reward = 0
        if next_status == "delivered":
            reward = (order["total_cents"] + 5) // 10
            cursor = db.execute(
                """UPDATE orders
                   SET delivery_status = 'delivered', driver_coin_reward = ?
                   WHERE id = ? AND assigned_driver_id = ?
                     AND delivery_status = 'out_for_delivery'""",
                (reward, order_id, g.user["id"]),
            )
            if cursor.rowcount != 1:
                db.rollback()
                flash("This order's delivery status has already changed.", "error")
                return redirect(url_for("driver_orders"))
            db.execute(
                """UPDATE users
                   SET driver_coin_balance = driver_coin_balance + ?
                   WHERE id = ?""",
                (reward, g.user["id"]),
            )
        else:
            db.execute(
                """UPDATE orders SET delivery_status = ?
                   WHERE id = ? AND assigned_driver_id = ?
                     AND delivery_status = 'assigned'""",
                (next_status, order_id, g.user["id"]),
            )
        db.commit()
        message = "Delivery status updated: %s." % DELIVERY_STATUS_LABELS[next_status]
        if next_status == "delivered":
            message += " You earned %.2f virtual coins." % (reward / 100)
        flash(message, "success")
        return redirect(url_for("driver_orders"))

    @app.route("/driver/orders/<int:order_id>/cancel", methods=("POST",))
    @roles_required("driver")
    def cancel_delivery_order(order_id):
        db = get_db()
        db.execute("BEGIN IMMEDIATE")
        order = db.execute(
            """SELECT delivery_status FROM orders
               WHERE id = ? AND assigned_driver_id = ?""",
            (order_id, g.user["id"]),
        ).fetchone()
        if order is None:
            db.rollback()
            abort(404)
        if order["delivery_status"] not in ("assigned", "out_for_delivery"):
            db.rollback()
            flash("Only active deliveries can be cancelled.", "error")
            return redirect(url_for("driver_orders"))

        replacement_driver_id = assign_next_driver(db, g.user["id"])
        next_status = "assigned" if replacement_driver_id is not None else "pending"
        cursor = db.execute(
            """UPDATE orders
               SET assigned_driver_id = ?, delivery_status = ?, driver_coin_reward = 0
               WHERE id = ? AND assigned_driver_id = ?
                 AND delivery_status IN ('assigned', 'out_for_delivery')""",
            (
                replacement_driver_id,
                next_status,
                order_id,
                g.user["id"],
            ),
        )
        if cursor.rowcount != 1:
            db.rollback()
            flash("This order's assignment has already changed.", "error")
            return redirect(url_for("driver_orders"))
        db.commit()
        if replacement_driver_id is not None:
            flash("Order cancelled and reassigned to another driver.", "success")
        else:
            flash("Order cancelled and returned for driver assignment.", "success")
        return redirect(url_for("driver_orders"))

    @app.route("/admin/shops")
    @roles_required("admin")
    def admin_shops():
        db = get_db()
        shop_count = db.execute("SELECT COUNT(*) FROM shops").fetchone()[0]
        pagination = product_pagination(
            shop_count, request.args.get("page", 1), "admin_shops", "page"
        )
        shops = db.execute(
            """SELECT s.*, u.name AS owner_name
               FROM shops s LEFT JOIN users u ON u.id = s.owner_id
               ORDER BY s.name LIMIT ? OFFSET ?""",
            (
                PRODUCTS_PER_PAGE,
                (pagination["page"] - 1) * PRODUCTS_PER_PAGE,
            ),
        ).fetchall()
        return render_template(
            "admin_shops.html", shops=shops, shop_pagination=pagination
        )

    @app.route("/admin/users")
    @roles_required("admin")
    def admin_users():
        db = get_db()
        user_count = db.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        pagination = product_pagination(
            user_count, request.args.get("page", 1), "admin_users", "page"
        )
        users = db.execute(
            """SELECT id, name, email, role, is_enabled FROM users
               ORDER BY id DESC LIMIT ? OFFSET ?""",
            (
                PRODUCTS_PER_PAGE,
                (pagination["page"] - 1) * PRODUCTS_PER_PAGE,
            ),
        ).fetchall()
        return render_template(
            "admin_users.html", users=users, user_pagination=pagination
        )

    @app.route("/admin/drivers")
    @roles_required("admin")
    def admin_drivers():
        db = get_db()
        driver_count = db.execute(
            "SELECT COUNT(*) FROM users WHERE role = 'driver'"
        ).fetchone()[0]
        pagination = product_pagination(
            driver_count, request.args.get("page", 1), "admin_drivers", "page"
        )
        drivers = db.execute(
            """SELECT id, name, email, is_enabled FROM users
               WHERE role = 'driver' ORDER BY id DESC LIMIT ? OFFSET ?""",
            (
                PRODUCTS_PER_PAGE,
                (pagination["page"] - 1) * PRODUCTS_PER_PAGE,
            ),
        ).fetchall()
        return render_template(
            "admin_drivers.html", drivers=drivers, driver_pagination=pagination
        )

    def admin_create_account(
        role_options, default_role, success_message, destination, fixed_role=None
    ):
        values = {"name": "", "email": "", "role": default_role}
        if request.method == "POST":
            values = {
                "name": request.form.get("name", "").strip(),
                "email": request.form.get("email", "").strip().lower(),
                "role": fixed_role or request.form.get("role", ""),
            }
            password = request.form.get("new_password", "")
            confirmation = request.form.get("confirm_password", "")
            errors = []
            if not values["name"] or len(values["name"]) > 80:
                errors.append("Name must be between 1 and 80 characters.")
            if len(values["email"]) > 254 or not EMAIL_PATTERN.fullmatch(values["email"]):
                errors.append("Enter a valid email address.")
            if values["role"] not in [value for value, _label in role_options]:
                errors.append("Choose a valid account type.")
            if fixed_role and request.form.get("role") != fixed_role:
                errors.append("Choose a valid account type.")
            if len(password) < 8 or not any(character.isalpha() for character in password) or not any(
                character.isdigit() for character in password
            ):
                errors.append("Password must be at least 8 characters and include a letter and a number.")
            if password != confirmation:
                errors.append("Passwords do not match.")

            db = get_db()
            if not errors and db.execute(
                "SELECT id FROM users WHERE lower(email) = ?", (values["email"],)
            ).fetchone():
                errors.append("An account with that email already exists.")
            if not errors:
                db.execute(
                    """INSERT INTO users (name, email, password_hash, role)
                       VALUES (?, ?, ?, ?)""",
                    (
                        values["name"],
                        values["email"],
                        generate_password_hash(password),
                        values["role"],
                    ),
                )
                db.commit()
                flash(success_message, "success")
                return redirect(url_for(destination))
            flash_errors(errors)

        return render_template(
            "user_form.html",
            values=values,
            role_options=role_options,
            creating=True,
            account_label="driver" if fixed_role == "driver" else "user",
            fixed_role=fixed_role is not None,
            action_url=url_for(request.endpoint),
            cancel_url=url_for(destination),
        )

    @app.route("/admin/users/new", methods=("GET", "POST"))
    @roles_required("admin")
    def admin_new_user():
        return admin_create_account(
            ACCOUNT_ROLE_OPTIONS, "user", "User created.", "admin_users"
        )

    @app.route("/admin/drivers/new", methods=("GET", "POST"))
    @roles_required("admin")
    def admin_new_driver():
        return admin_create_account(
            (("driver", "Driver"),),
            "driver",
            "Driver created.",
            "admin_drivers",
            fixed_role="driver",
        )

    @app.route("/admin/products")
    @roles_required("admin")
    def admin_products():
        db = get_db()
        product_count = db.execute("SELECT COUNT(*) FROM products").fetchone()[0]
        product_pagination_info = product_pagination(
            product_count,
            request.args.get("page", 1),
            "admin_products",
            "page",
        )
        products = db.execute(
            """SELECT p.*, s.name AS shop_name
               FROM products p JOIN shops s ON s.id = p.shop_id
               ORDER BY p.id DESC LIMIT ? OFFSET ?""",
            (
                PRODUCTS_PER_PAGE,
                (product_pagination_info["page"] - 1) * PRODUCTS_PER_PAGE,
            ),
        ).fetchall()
        return render_template(
            "admin_products.html",
            products=products,
            product_pagination=product_pagination_info,
        )

    @app.route("/admin/users/<int:user_id>/edit", methods=("GET", "POST"))
    @roles_required("admin")
    def edit_user(user_id):
        db = get_db()
        user = db.execute(
            "SELECT id, name, email, role, is_enabled FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
        if user is None:
            abort(404)

        role_options = ACCOUNT_ROLE_OPTIONS
        values = {
            "name": user["name"],
            "email": user["email"],
            "role": user["role"],
        }
        errors = []
        if request.method == "POST":
            values = {
                "name": request.form.get("name", "").strip(),
                "email": request.form.get("email", "").strip().lower(),
                "role": request.form.get("role", ""),
            }
            password = request.form.get("new_password", "")
            confirmation = request.form.get("confirm_password", "")
            if not values["name"] or len(values["name"]) > 80:
                errors.append("Name must be between 1 and 80 characters.")
            if len(values["email"]) > 254 or not EMAIL_PATTERN.fullmatch(values["email"]):
                errors.append("Enter a valid email address.")
            if values["role"] not in [value for value, _label in role_options]:
                errors.append("Choose a valid account type.")
            if password and (
                len(password) < 8
                or not any(character.isalpha() for character in password)
                or not any(character.isdigit() for character in password)
            ):
                errors.append("Password must be at least 8 characters and include a letter and a number.")
            if password != confirmation:
                errors.append("Passwords do not match.")
            if values["role"] != "admin" and user["role"] == "admin":
                if user["id"] == g.user["id"]:
                    errors.append("You cannot remove your own admin role.")
                elif enabled_admin_count() <= 1 and user["is_enabled"]:
                    errors.append("The last enabled admin must remain an admin.")
            if not errors and db.execute(
                "SELECT id FROM users WHERE lower(email) = ? AND id != ?",
                (values["email"], user_id),
            ).fetchone():
                errors.append("An account with that email already exists.")

            if not errors:
                if user["role"] == "driver" and values["role"] != "driver":
                    release_driver_orders(user_id)
                if password:
                    db.execute(
                        """UPDATE users SET name = ?, email = ?, role = ?, password_hash = ?
                           WHERE id = ?""",
                        (
                            values["name"],
                            values["email"],
                            values["role"],
                            generate_password_hash(password),
                            user_id,
                        ),
                    )
                else:
                    db.execute(
                        "UPDATE users SET name = ?, email = ?, role = ? WHERE id = ?",
                        (values["name"], values["email"], values["role"], user_id),
                    )
                db.commit()
                flash("User updated.", "success")
                return redirect(url_for("admin_users"))
            flash_errors(errors)

        return render_template(
            "user_form.html",
            user=user,
            values=values,
            role_options=role_options,
            creating=False,
            account_label="user",
            fixed_role=False,
            cancel_url=url_for("admin_users"),
            action_url=url_for("edit_user", user_id=user_id),
        )

    @app.route("/admin/users/<int:user_id>/toggle", methods=("POST",))
    @roles_required("admin")
    def toggle_user_status(user_id):
        db = get_db()
        user = db.execute(
            "SELECT id, role, is_enabled FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        if user is None:
            abort(404)
        if user_id == g.user["id"]:
            flash("You cannot disable your own admin account.", "error")
            return redirect(url_for("admin_users"))
        if user["role"] == "admin" and user["is_enabled"] and enabled_admin_count() <= 1:
            flash("The last enabled admin cannot be disabled.", "error")
            return redirect(url_for("admin_users"))

        is_enabled = 0 if user["is_enabled"] else 1
        if user["role"] == "driver" and not is_enabled:
            release_driver_orders(user_id)
        db.execute("UPDATE users SET is_enabled = ? WHERE id = ?", (is_enabled, user_id))
        db.commit()
        flash("User enabled." if is_enabled else "User disabled.", "success")
        return redirect(url_for("admin_users"))

    @app.route("/admin/users/<int:user_id>/delete", methods=("POST",))
    @roles_required("admin")
    def delete_user(user_id):
        db = get_db()
        user = db.execute(
            "SELECT id, role, is_enabled FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        if user is None:
            abort(404)
        if user_id == g.user["id"]:
            flash("You cannot delete your own admin account.", "error")
            return redirect(url_for("admin_users"))
        if user["role"] == "admin" and user["is_enabled"] and enabled_admin_count() <= 1:
            flash("The last enabled admin cannot be deleted.", "error")
            return redirect(url_for("admin_users"))
        if user["role"] == "driver":
            release_driver_orders(user_id)
        db.execute("DELETE FROM users WHERE id = ?", (user_id,))
        db.commit()
        flash("User deleted.", "success")
        return redirect(url_for("admin_users"))

    @app.route("/admin/shops/<int:shop_id>/toggle", methods=("POST",))
    @roles_required("admin")
    def toggle_shop_status(shop_id):
        db = get_db()
        shop = db.execute(
            "SELECT is_enabled FROM shops WHERE id = ?", (shop_id,)
        ).fetchone()
        if shop is None:
            abort(404)
        is_enabled = 0 if shop["is_enabled"] else 1
        db.execute(
            "UPDATE shops SET is_enabled = ? WHERE id = ?", (is_enabled, shop_id)
        )
        db.commit()
        flash("Shop enabled." if is_enabled else "Shop disabled.", "success")
        return redirect(url_for("admin_shops"))

    @app.route("/products/export.pdf")
    @roles_required("vendor", "shop", "admin")
    def export_products_pdf():
        db = get_db()
        shop = None
        if "shop_id" in request.args:
            try:
                shop_id = int(request.args["shop_id"])
            except ValueError:
                abort(404)
            shop = get_shop_for_actor(shop_id)

        conditions = []
        parameters = []
        if g.user["role"] != "admin":
            conditions.append("s.owner_id = ?")
            parameters.append(g.user["id"])
        if shop is not None:
            conditions.append("s.id = ?")
            parameters.append(shop["id"])
        query = """SELECT p.name, s.name AS shop_name, p.category,
                          p.price_cents, p.is_available
                   FROM products p JOIN shops s ON s.id = p.shop_id"""
        if conditions:
            query += " WHERE " + " AND ".join(conditions)
        query += " ORDER BY p.id DESC"
        products = db.execute(query, parameters).fetchall()

        styles = getSampleStyleSheet()
        title = "Products - %s" % shop["name"] if shop else "Product list"
        title_style = ParagraphStyle("ProductListTitle", parent=styles["Title"], alignment=0)
        cell_style = ParagraphStyle("ProductListCell", parent=styles["BodyText"], fontSize=8, leading=10)
        header_style = ParagraphStyle(
            "ProductListHeader",
            parent=cell_style,
            textColor=colors.white,
            fontName="Helvetica-Bold",
        )
        rows = [[
            Paragraph("Product", header_style),
            Paragraph("Shop", header_style),
            Paragraph("Category", header_style),
            Paragraph("Availability", header_style),
            Paragraph("Price", header_style),
        ]]
        for product in products:
            rows.append([
                Paragraph(escape(product["name"]), cell_style),
                Paragraph(escape(product["shop_name"]), cell_style),
                Paragraph(escape(product["category"]), cell_style),
                Paragraph("Available" if product["is_available"] else "Unavailable", cell_style),
                Paragraph("$%.2f" % (product["price_cents"] / 100), cell_style),
            ])

        pdf_buffer = BytesIO()
        document = SimpleDocTemplate(
            pdf_buffer,
            pagesize=landscape(A4),
            rightMargin=36,
            leftMargin=36,
            topMargin=36,
            bottomMargin=36,
            pageCompression=0,
            title=title,
        )
        content = [Paragraph(escape(title), title_style), Spacer(1, 14)]
        if products:
            table = Table(rows, colWidths=(230, 180, 120, 110, 110), repeatRows=1)
            table.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#243f35")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), (
                    colors.white,
                    colors.HexColor("#f4f5f0"),
                )),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#dce1d8")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                ("TOPPADDING", (0, 0), (-1, -1), 7),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
            ]))
            content.append(table)
        else:
            content.append(Paragraph("No products found.", cell_style))
        document.build(content)
        pdf_buffer.seek(0)
        filename = "products-%s.pdf" % shop["id"] if shop else "products.pdf"
        return send_file(
            pdf_buffer,
            mimetype="application/pdf",
            as_attachment=True,
            download_name=filename,
        )

    @app.cli.command("create-admin")
    def create_admin():
        """Create an administrator account for this marketplace."""
        name = click.prompt("Admin name").strip()
        email = click.prompt("Admin email").strip().lower()
        password = click.prompt(
            "Admin password",
            hide_input=True,
            confirmation_prompt=True,
        )
        if (
            not name
            or len(name) > 80
            or len(email) > 254
            or not EMAIL_PATTERN.fullmatch(email)
            or len(password) < 8
            or not any(char.isalpha() for char in password)
            or not any(char.isdigit() for char in password)
        ):
            raise click.ClickException("Enter a valid name, email, and password.")
        db = get_db()
        try:
            db.execute(
                "INSERT INTO users (name, email, password_hash, role) VALUES (?, ?, ?, 'admin')",
                (name, email, generate_password_hash(password)),
            )
            db.commit()
        except sqlite3.IntegrityError as error:
            raise click.ClickException("That email already has an account.") from error
        click.echo("Administrator account created.")

    return app


app = create_app()


if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1")
