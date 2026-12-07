"""Идемпотентное заполнение базы вымышленными учебными данными.
Запускайте из каталога проекта командой: python seed.py
"""
from datetime import datetime, timedelta, timezone

from app import app, add_history, get_db, init_db

PRODUCTS = [
    ("SKU-001", "Беспроводная мышь", "1290.00"),
    ("SKU-002", "Клавиатура", "2490.00"),
    ("SKU-003", "USB-хаб", "990.00"),
    ("SKU-004", "Монитор 24 дюйма", "12990.00"),
    ("SKU-005", "Веб-камера", "3590.00"),
    ("SKU-006", "Наушники", "4990.00"),
    ("SKU-007", "Коврик для мыши", "490.00"),
    ("SKU-008", "Флеш-накопитель 64 ГБ", "790.00"),
    ("SKU-009", "Подставка для ноутбука", "1890.00"),
    ("SKU-010", "Микрофон", "2990.00"),
]

CUSTOMERS = [
    ("Анна Смирнова", "+7 900 000-00-01", "anna@example.test"),
    ("Иван Петров", "+7 900 000-00-02", "ivan@example.test"),
    ("Мария Кузнецова", "+7 900 000-00-03", None),
    ("Алексей Соколов", "+7 900 000-00-04", "alex@example.test"),
    ("Елена Попова", "+7 900 000-00-05", None),
    ("Дмитрий Волков", "+7 900 000-00-06", "dmitry@example.test"),
    ("Ольга Морозова", "+7 900 000-00-07", None),
    ("Сергей Новиков", "+7 900 000-00-08", "sergey@example.test"),
]

# 15 заказов на разных этапах; среди отменённых ровно один оплаченный.
ORDER_STATES = [
    ("Новый", False), ("Новый", False), ("Новый", True),
    ("Подтверждён", False), ("Подтверждён", True), ("Подтверждён", False),
    ("Отправлен", True), ("Отправлен", False), ("Отправлен", True),
    ("Завершён", True), ("Завершён", True), ("Завершён", True), ("Завершён", True),
    ("Отменён", True), ("Отменён", False),
]


def seed_demo_data() -> dict[str, int]:
    with app.app_context():
        init_db()
        db = get_db()
        for sku, name, price in PRODUCTS:
            # Не перезаписываем данные, которые оператор мог изменить вручную.
            from app import parse_price
            db.execute(
                "INSERT OR IGNORE INTO products(sku,name,price_cents,active) VALUES(?,?,?,1)",
                (sku, name, parse_price(price)),
            )
        for name, phone, email in CUSTOMERS:
            exists = db.execute("SELECT id FROM customers WHERE name=? AND phone=?", (name, phone)).fetchone()
            if not exists:
                db.execute(
                    "INSERT INTO customers(name,phone,email) VALUES(?,?,?)",
                    (name, phone, email),
                )
        db.commit()

        product_rows = db.execute("SELECT id,sku,price_cents FROM products WHERE sku LIKE 'SKU-%' ORDER BY sku").fetchall()
        customer_rows = db.execute("SELECT id,phone FROM customers WHERE phone LIKE '+7 900 000-00-%' ORDER BY phone").fetchall()
        product_by_sku = {row["sku"]: row for row in product_rows}
        customer_by_phone = {row["phone"]: row for row in customer_rows}
        now = datetime.now(timezone.utc)

        for index, (status, paid) in enumerate(ORDER_STATES, start=1):
            number = f"DEMO-{index:03d}"
            if db.execute("SELECT id FROM orders WHERE number=?", (number,)).fetchone():
                continue
            phone = CUSTOMERS[(index - 1) % len(CUSTOMERS)][1]
            customer_id = customer_by_phone[phone]["id"]
            created_at = (now - timedelta(days=15 - index)).isoformat(timespec="seconds")
            cancel_note = "Требуется ручной возврат" if status == "Отменён" and paid else ""
            cursor = db.execute(
                """INSERT INTO orders(number,created_at,customer_id,address,status,payment_status,cancel_note)
                VALUES(?,?,?,?,?,?,?)""",
                (number, created_at, customer_id,
                 f"Учебный адрес, дом {index}" if index % 4 else "",
                 status, "Оплачен" if paid else "Не оплачен", cancel_note),
            )
            order_id = cursor.lastrowid
            sku1 = f"SKU-{((index - 1) % 10) + 1:03d}"
            product1 = product_by_sku[sku1]
            db.execute(
                "INSERT INTO order_items(order_id,product_id,quantity,price_cents) VALUES(?,?,?,?)",
                (order_id, product1["id"], (index % 3) + 1, product1["price_cents"]),
            )
            if index % 3 == 0:
                sku2 = f"SKU-{(index % 10) + 1:03d}"
                product2 = product_by_sku[sku2]
                db.execute(
                    "INSERT INTO order_items(order_id,product_id,quantity,price_cents) VALUES(?,?,?,?)",
                    (order_id, product2["id"], 1, product2["price_cents"]),
                )
            add_history(db, order_id, "Демонстрационный заказ создан")
            if status != "Новый":
                add_history(db, order_id, f"Демонстрационный статус: {status}")
            if paid:
                add_history(db, order_id, "Оплата отмечена вручную")
            if cancel_note:
                add_history(db, order_id, "Требуется ручной возврат денежных средств")

        db.commit()
        return {
            "products": db.execute("SELECT COUNT(*) FROM products WHERE sku LIKE 'SKU-%'").fetchone()[0],
            "customers": db.execute("SELECT COUNT(*) FROM customers WHERE phone LIKE '+7 900 000-00-%'").fetchone()[0],
            "orders": db.execute("SELECT COUNT(*) FROM orders WHERE number LIKE 'DEMO-%'").fetchone()[0],
        }


if __name__ == "__main__":
    counts = seed_demo_data()
    print("Учебные данные готовы (повторный запуск не создаёт дубли):")
    for key, value in counts.items():
        print(f"  {key}: {value}")
