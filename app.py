from __future__ import annotations

import os
import secrets
import sqlite3
from datetime import date, datetime, time, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from flask import Flask, abort, flash, g, redirect, render_template, request, session, url_for

load_dotenv()
BASE_DIR = Path(__file__).resolve().parent
MOSCOW_TZ = ZoneInfo("Europe/Moscow")
UTC = timezone.utc

app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.getenv("SECRET_KEY", "local-development-key-change-me"),
    DATABASE=os.getenv("DATABASE", str(BASE_DIR / "instance" / "orders.db")),
)

STATUSES = ("Новый", "Подтверждён", "Отправлен", "Завершён", "Отменён")
PAYMENT_STATUSES = ("Не оплачен", "Оплачен")
TRANSITIONS = {
    "Новый": {"Подтверждён", "Отменён"},
    "Подтверждён": {"Отправлен", "Отменён"},
    "Отправлен": {"Завершён"},
    "Завершён": set(),
    "Отменён": set(),
}

SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sku TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    price_cents INTEGER NOT NULL CHECK(price_cents >= 0),
    active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1))
);
CREATE TABLE IF NOT EXISTS customers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    phone TEXT NOT NULL,
    email TEXT
);
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    number TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    address TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL CHECK(status IN ('Новый','Подтверждён','Отправлен','Завершён','Отменён')),
    payment_status TEXT NOT NULL CHECK(payment_status IN ('Не оплачен','Оплачен')),
    cancel_note TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS order_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    product_id INTEGER NOT NULL REFERENCES products(id),
    quantity INTEGER NOT NULL CHECK(quantity > 0),
    price_cents INTEGER NOT NULL CHECK(price_cents >= 0)
);
CREATE TABLE IF NOT EXISTS order_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    message TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_orders_created_at ON orders(created_at);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status);
CREATE INDEX IF NOT EXISTS idx_orders_customer ON orders(customer_id);
CREATE INDEX IF NOT EXISTS idx_items_order ON order_items(order_id);
"""


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        db_path = Path(app.config["DATABASE"])
        db_path.parent.mkdir(parents=True, exist_ok=True)
        g.db = sqlite3.connect(str(db_path))
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
        g.db.execute("PRAGMA busy_timeout = 5000")
    return g.db


@app.teardown_appcontext
def close_db(_error=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db() -> None:
    db = get_db()
    db.executescript(SCHEMA)
    db.commit()


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def parse_price(value: str) -> int:
    """Convert a user-entered price to integer kopecks without float arithmetic."""
    try:
        amount = Decimal((value or "").strip().replace(" ", "").replace(",", "."))
    except (InvalidOperation, AttributeError):
        raise ValueError("Введите корректную цену, например 1250 или 1250,50")
    if not amount.is_finite() or amount < 0:
        raise ValueError("Цена должна быть неотрицательным числом")
    if amount.as_tuple().exponent < -2:
        raise ValueError("Цена может содержать не более двух знаков после запятой")
    return int(amount * 100)


def parse_positive_int(value: str, label: str = "Количество") -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{label}: введите целое число больше нуля")
    if number <= 0:
        raise ValueError(f"{label}: введите целое число больше нуля")
    return number


def parse_date(value: str) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError("Дата должна быть в формате ГГГГ-ММ-ДД")


def moscow_day_utc_bounds(day: date, end: bool = False) -> str:
    local_time = time.max if end else time.min
    local_dt = datetime.combine(day, local_time, tzinfo=MOSCOW_TZ)
    return local_dt.astimezone(UTC).isoformat(timespec="microseconds")


def add_history(db: sqlite3.Connection, order_id: int, message: str) -> None:
    db.execute(
        "INSERT INTO order_history(order_id, created_at, message) VALUES(?,?,?)",
        (order_id, utc_now_iso(), message),
    )


@app.template_filter("money")
def money(cents: int | None) -> str:
    value = int(cents or 0)
    rubles, kopecks = divmod(value, 100)
    return f"{rubles:,}".replace(",", " ") + f",{kopecks:02d} ₽"


@app.template_filter("price_input")
def price_input(cents: int | None) -> str:
    value = int(cents or 0)
    rubles, kopecks = divmod(value, 100)
    return f"{rubles}.{kopecks:02d}"


@app.template_filter("moscow")
def moscow_datetime(value: str | None) -> str:
    if not value:
        return "—"
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(MOSCOW_TZ).strftime("%d.%m.%Y %H:%M")
    except (ValueError, TypeError):
        return str(value)


@app.before_request
def ensure_csrf_token() -> None:
    session.setdefault("_csrf_token", secrets.token_urlsafe(32))
    if request.method == "POST":
        submitted = request.form.get("_csrf_token", "")
        if not submitted or not secrets.compare_digest(submitted, session.get("_csrf_token", "")):
            abort(400, description="Проверка безопасности формы не пройдена. Обновите страницу и повторите действие.")


@app.context_processor
def inject_template_globals():
    return {
        "csrf_token": session.get("_csrf_token", ""),
        "statuses": STATUSES,
        "payment_statuses": PAYMENT_STATUSES,
    }


@app.errorhandler(400)
def bad_request(error):
    return render_template("error.html", code=400, message=getattr(error, "description", "Некорректный запрос")), 400


@app.errorhandler(404)
def not_found(_error):
    return render_template("error.html", code=404, message="Запрошенная запись не найдена"), 404


@app.route("/")
def index():
    db = get_db()
    q = request.args.get("q", "").strip()
    selected_status = request.args.get("status", "")
    selected_payment = request.args.get("payment", "")
    date_from_raw, date_to_raw = request.args.get("from", ""), request.args.get("to", "")
    clauses, params = [], []
    if q:
        clauses.append("(o.number LIKE ? OR c.name LIKE ?)")
        params.extend((f"%{q}%", f"%{q}%"))
    if selected_status in STATUSES:
        clauses.append("o.status=?")
        params.append(selected_status)
    if selected_payment in PAYMENT_STATUSES:
        clauses.append("o.payment_status=?")
        params.append(selected_payment)
    try:
        from_day, to_day = parse_date(date_from_raw), parse_date(date_to_raw)
        if from_day and to_day and from_day > to_day:
            raise ValueError("Начальная дата не может быть позже конечной")
        if from_day:
            clauses.append("o.created_at >= ?")
            params.append(moscow_day_utc_bounds(from_day))
        if to_day:
            clauses.append("o.created_at <= ?")
            params.append(moscow_day_utc_bounds(to_day, end=True))
    except ValueError as exc:
        flash(str(exc), "error")
        date_from_raw = date_to_raw = ""
    where_sql = " WHERE " + " AND ".join(clauses) if clauses else ""
    orders = db.execute(
        f"""SELECT o.*, c.name AS customer_name,
        COALESCE((SELECT SUM(i.quantity*i.price_cents) FROM order_items i WHERE i.order_id=o.id),0) AS total_cents
        FROM orders o JOIN customers c ON c.id=o.customer_id {where_sql}
        ORDER BY o.created_at DESC, o.id DESC""",
        params,
    ).fetchall()
    totals = db.execute(
        """SELECT o.status, COALESCE(SUM(i.quantity*i.price_cents),0) AS amount
        FROM orders o LEFT JOIN order_items i ON i.order_id=o.id GROUP BY o.status"""
    ).fetchall()
    totals_by_status = {row["status"]: row["amount"] for row in totals}
    return render_template(
        "index.html", orders=orders, totals_by_status=totals_by_status, q=q,
        selected_status=selected_status, payment=selected_payment,
        date_from=date_from_raw, date_to=date_to_raw,
    )


@app.route("/products", methods=["GET", "POST"])
def products():
    db = get_db()
    if request.method == "POST":
        sku, name = request.form.get("sku", "").strip(), request.form.get("name", "").strip()
        try:
            price_cents = parse_price(request.form.get("price", ""))
            if not sku or not name:
                raise ValueError("Артикул и название обязательны")
            db.execute(
                "INSERT INTO products(sku,name,price_cents,active) VALUES(?,?,?,?)",
                (sku, name, price_cents, int(request.form.get("active") == "on")),
            )
            db.commit()
            flash("Товар добавлен", "success")
        except ValueError as exc:
            db.rollback(); flash(str(exc), "error")
        except sqlite3.IntegrityError:
            db.rollback(); flash("Товар с таким артикулом уже существует", "error")
        return redirect(url_for("products"))
    rows = db.execute("SELECT * FROM products ORDER BY name COLLATE NOCASE").fetchall()
    return render_template("products.html", products=rows)


@app.route("/products/<int:product_id>/edit", methods=["GET", "POST"])
def edit_product(product_id: int):
    db = get_db()
    product = db.execute("SELECT * FROM products WHERE id=?", (product_id,)).fetchone()
    if not product:
        abort(404)
    if request.method == "POST":
        sku, name = request.form.get("sku", "").strip(), request.form.get("name", "").strip()
        try:
            price_cents = parse_price(request.form.get("price", ""))
            if not sku or not name:
                raise ValueError("Артикул и название обязательны")
            db.execute(
                "UPDATE products SET sku=?,name=?,price_cents=?,active=? WHERE id=?",
                (sku, name, price_cents, int(request.form.get("active") == "on"), product_id),
            )
            db.commit(); flash("Товар обновлён", "success")
            return redirect(url_for("products"))
        except ValueError as exc:
            flash(str(exc), "error")
        except sqlite3.IntegrityError:
            db.rollback(); flash("Такой артикул уже используется другим товаром", "error")
    return render_template("product_edit.html", product=product)


@app.route("/products/<int:product_id>/toggle", methods=["POST"])
def toggle_product(product_id: int):
    db = get_db()
    cur = db.execute("UPDATE products SET active=1-active WHERE id=?", (product_id,))
    if cur.rowcount == 0:
        abort(404)
    db.commit()
    flash("Активность товара изменена", "success")
    return redirect(url_for("products"))


@app.route("/customers", methods=["GET", "POST"])
def customers():
    db = get_db()
    if request.method == "POST":
        name, phone = request.form.get("name", "").strip(), request.form.get("phone", "").strip()
        email = request.form.get("email", "").strip() or None
        if not name or not phone:
            flash("Имя и телефон обязательны", "error")
        else:
            db.execute("INSERT INTO customers(name,phone,email) VALUES(?,?,?)", (name, phone, email))
            db.commit(); flash("Клиент добавлен", "success")
        return redirect(url_for("customers"))
    rows = db.execute("SELECT * FROM customers ORDER BY name COLLATE NOCASE").fetchall()
    return render_template("customers.html", customers=rows)


@app.route("/customers/<int:customer_id>/edit", methods=["GET", "POST"])
def edit_customer(customer_id: int):
    db = get_db()
    customer = db.execute("SELECT * FROM customers WHERE id=?", (customer_id,)).fetchone()
    if not customer:
        abort(404)
    if request.method == "POST":
        name, phone = request.form.get("name", "").strip(), request.form.get("phone", "").strip()
        email = request.form.get("email", "").strip() or None
        if not name or not phone:
            flash("Имя и телефон обязательны", "error")
        else:
            db.execute("UPDATE customers SET name=?,phone=?,email=? WHERE id=?", (name, phone, email, customer_id))
            db.commit(); flash("Данные клиента обновлены", "success")
            return redirect(url_for("customers"))
    return render_template("customer_edit.html", customer=customer)


def fetch_active_product(db: sqlite3.Connection, product_id: int):
    return db.execute("SELECT id,price_cents,active FROM products WHERE id=?", (product_id,)).fetchone()


@app.route("/orders/new", methods=["GET", "POST"])
def new_order():
    db = get_db()
    if request.method == "POST":
        try:
            customer_id = parse_positive_int(request.form.get("customer_id", ""), "Клиент")
            if not db.execute("SELECT id FROM customers WHERE id=?", (customer_id,)).fetchone():
                raise ValueError("Выбранный клиент не найден")
            product_ids = request.form.getlist("product_id[]")
            quantities = request.form.getlist("quantity[]")
            if len(product_ids) != len(quantities):
                raise ValueError("Проверьте состав заказа")
            aggregated: dict[int, int] = {}
            for raw_id, raw_quantity in zip(product_ids, quantities):
                if not raw_id:
                    continue
                product_id = parse_positive_int(raw_id, "Товар")
                quantity = parse_positive_int(raw_quantity)
                product = fetch_active_product(db, product_id)
                if not product or not product["active"]:
                    raise ValueError("Выбранный товар не найден или неактивен")
                aggregated[product_id] = aggregated.get(product_id, 0) + quantity
            if not aggregated:
                raise ValueError("Добавьте хотя бы один товар")
            number = f"ORD-{datetime.now(MOSCOW_TZ):%Y%m%d}-{secrets.token_hex(3).upper()}"
            cursor = db.execute(
                "INSERT INTO orders(number,created_at,customer_id,address,status,payment_status) VALUES(?,?,?,?,?,?)",
                (number, utc_now_iso(), customer_id, request.form.get("address", "").strip(), "Новый", "Не оплачен"),
            )
            order_id = cursor.lastrowid
            db.executemany(
                "INSERT INTO order_items(order_id,product_id,quantity,price_cents) VALUES(?,?,?,?)",
                [(order_id, pid, qty, fetch_active_product(db, pid)["price_cents"]) for pid, qty in aggregated.items()],
            )
            add_history(db, order_id, "Заказ создан")
            db.commit(); flash("Заказ успешно создан", "success")
            return redirect(url_for("order_detail", order_id=order_id))
        except (ValueError, sqlite3.Error) as exc:
            db.rollback(); flash(str(exc) or "Не удалось создать заказ", "error")
    return render_template(
        "order_new.html",
        products=db.execute("SELECT * FROM products WHERE active=1 ORDER BY name").fetchall(),
        customers=db.execute("SELECT * FROM customers ORDER BY name").fetchall(),
    )


@app.route("/orders/<int:order_id>")
def order_detail(order_id: int):
    db = get_db()
    order = db.execute(
        """SELECT o.*, c.name AS customer_name, c.phone, c.email,
        COALESCE(SUM(i.quantity*i.price_cents),0) AS total_cents
        FROM orders o JOIN customers c ON c.id=o.customer_id
        LEFT JOIN order_items i ON i.order_id=o.id WHERE o.id=? GROUP BY o.id""",
        (order_id,),
    ).fetchone()
    if not order:
        abort(404)
    items = db.execute(
        """SELECT i.*, p.name AS product_name, p.sku, p.active AS product_active
        FROM order_items i JOIN products p ON p.id=i.product_id WHERE i.order_id=? ORDER BY i.id""",
        (order_id,),
    ).fetchall()
    history = db.execute("SELECT * FROM order_history WHERE order_id=? ORDER BY id DESC", (order_id,)).fetchall()
    available_products = db.execute("SELECT * FROM products ORDER BY name").fetchall()
    return render_template(
        "order_detail.html", order=order, items=items, history=history,
        allowed=sorted(TRANSITIONS[order["status"]]), products=available_products,
    )


@app.route("/orders/<int:order_id>/items", methods=["POST"])
def update_order_items(order_id: int):
    db = get_db()
    order = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    if not order:
        abort(404)
    if order["status"] != "Новый":
        flash("Состав можно редактировать только у нового заказа", "error")
        return redirect(url_for("order_detail", order_id=order_id))
    try:
        raw_ids = request.form.getlist("product_id[]")
        raw_quantities = request.form.getlist("quantity[]")
        raw_item_ids = request.form.getlist("item_id[]")
        if not (len(raw_ids) == len(raw_quantities) == len(raw_item_ids)):
            raise ValueError("Проверьте строки состава заказа")
        old_items = {row["id"]: row for row in db.execute("SELECT * FROM order_items WHERE order_id=?", (order_id,))}
        new_items = []
        seen_products = set()
        for raw_item_id, raw_product_id, raw_quantity in zip(raw_item_ids, raw_ids, raw_quantities):
            if not raw_product_id:
                continue
            product_id = parse_positive_int(raw_product_id, "Товар")
            quantity = parse_positive_int(raw_quantity)
            if product_id in seen_products:
                raise ValueError("Один товар должен быть указан одной строкой. Измените его количество в существующей строке")
            seen_products.add(product_id)
            product = fetch_active_product(db, product_id)
            if not product:
                raise ValueError("Выбранный товар не найден")
            existing = None
            if raw_item_id:
                item_id = parse_positive_int(raw_item_id, "Строка заказа")
                existing = old_items.get(item_id)
                if not existing:
                    raise ValueError("Строка заказа не принадлежит этому заказу")
            if existing and existing["product_id"] == product_id:
                snapshot_price = existing["price_cents"]
            else:
                if not product["active"]:
                    raise ValueError("Нельзя добавить неактивный товар в заказ")
                snapshot_price = product["price_cents"]
            new_items.append((product_id, quantity, snapshot_price))
        if not new_items:
            raise ValueError("В заказе должна остаться хотя бы одна товарная строка")
        db.execute("DELETE FROM order_items WHERE order_id=?", (order_id,))
        db.executemany(
            "INSERT INTO order_items(order_id,product_id,quantity,price_cents) VALUES(?,?,?,?)",
            [(order_id, pid, qty, price) for pid, qty, price in new_items],
        )
        add_history(db, order_id, "Состав заказа изменён")
        db.commit(); flash("Состав заказа сохранён", "success")
    except (ValueError, sqlite3.Error) as exc:
        db.rollback(); flash(str(exc) or "Не удалось сохранить состав заказа", "error")
    return redirect(url_for("order_detail", order_id=order_id))


@app.route("/orders/<int:order_id>/status", methods=["POST"])
def change_status(order_id: int):
    db = get_db()
    order = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    if not order:
        abort(404)
    new_status = request.form.get("status", "")
    if new_status not in TRANSITIONS.get(order["status"], set()):
        flash("Такой переход статуса запрещён", "error")
    elif new_status == "Отправлен" and not order["address"].strip():
        flash("Для отправки необходимо указать адрес доставки", "error")
    elif new_status == "Завершён" and order["payment_status"] != "Оплачен":
        flash("Нельзя завершить неоплаченный заказ", "error")
    else:
        cancel_note = "Требуется ручной возврат" if new_status == "Отменён" and order["payment_status"] == "Оплачен" else ""
        db.execute("UPDATE orders SET status=?,cancel_note=? WHERE id=?", (new_status, cancel_note, order_id))
        add_history(db, order_id, f"Статус изменён: {order['status']} → {new_status}")
        if cancel_note:
            add_history(db, order_id, "Требуется ручной возврат денежных средств")
        db.commit(); flash("Статус заказа обновлён", "success")
    return redirect(url_for("order_detail", order_id=order_id))


@app.route("/orders/<int:order_id>/payment", methods=["POST"])
def change_payment(order_id: int):
    db = get_db()
    order = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    if not order:
        abort(404)
    payment = request.form.get("payment", "")
    if payment not in PAYMENT_STATUSES:
        flash("Выберите корректный статус оплаты", "error")
    elif payment == order["payment_status"]:
        flash("Статус оплаты не изменился", "info")
    elif order["status"] in ("Завершён", "Отменён") and order["payment_status"] == "Оплачен" and payment == "Не оплачен":
        flash("Нельзя автоматически снять оплату с завершённого или отменённого заказа. Возврат выполняется вручную.", "error")
    else:
        db.execute("UPDATE orders SET payment_status=? WHERE id=?", (payment, order_id))
        add_history(db, order_id, f"Статус оплаты изменён: {payment}")
        if order["status"] == "Отменён" and payment == "Оплачен":
            db.execute("UPDATE orders SET cancel_note='Требуется ручной возврат' WHERE id=?", (order_id,))
            add_history(db, order_id, "Заказ отменён и оплачен: требуется ручной возврат")
        db.commit(); flash("Статус оплаты обновлён", "success")
    return redirect(url_for("order_detail", order_id=order_id))


@app.route("/orders/<int:order_id>/address", methods=["POST"])
def change_address(order_id: int):
    db = get_db()
    order = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    if not order:
        abort(404)
    if order["status"] not in ("Новый", "Подтверждён"):
        flash("Адрес можно изменить только до отправки заказа", "error")
    else:
        address = request.form.get("address", "").strip()
        if address != order["address"]:
            db.execute("UPDATE orders SET address=? WHERE id=?", (address, order_id))
            add_history(db, order_id, "Адрес доставки изменён")
            db.commit(); flash("Адрес обновлён", "success")
    return redirect(url_for("order_detail", order_id=order_id))


@app.cli.command("init-db")
def init_db_command():
    """Create the database schema without deleting existing data."""
    init_db()
    print(f"База данных инициализирована: {app.config['DATABASE']}")


if __name__ == "__main__":
    with app.app_context():
        init_db()
    app.run(host="127.0.0.1", port=5000, debug=False)
