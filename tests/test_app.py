from app import app, get_db


def add_base_data():
    db = get_db()
    db.execute("INSERT INTO customers(name,phone) VALUES('Тестовый клиент','+70000000000')")
    db.execute("INSERT INTO products(sku,name,price_cents,active) VALUES('T-500','Товар 500',50000,1)")
    db.execute("INSERT INTO products(sku,name,price_cents,active) VALUES('T-300','Товар 300',30000,1)")
    db.commit()


def make_order(client, csrf, address=""):
    return client.post("/orders/new", data={
        "_csrf_token": csrf,
        "customer_id": "1",
        "address": address,
        "product_id[]": ["1", "2"],
        "quantity[]": ["2", "1"],
    }, follow_redirects=True)


def test_csrf_required(client):
    response = client.post("/customers", data={"name": "X", "phone": "111"})
    assert response.status_code == 400


def test_acceptance_order_total_and_price_snapshot(client, csrf):
    with app.app_context():
        add_base_data()
    response = make_order(client, csrf)
    assert response.status_code == 200
    assert "1 300,00 ₽" in response.get_data(as_text=True)
    with app.app_context():
        db = get_db()
        db.execute("UPDATE products SET price_cents=90000 WHERE id=1")
        db.commit()
    page = client.get("/orders/1")
    assert "1 300,00 ₽" in page.get_data(as_text=True)
    with app.app_context():
        items = get_db().execute("SELECT price_cents FROM order_items WHERE order_id=1 ORDER BY product_id").fetchall()
        assert [row[0] for row in items] == [50000, 30000]


def test_edit_composition_only_new_and_keep_snapshot(client, csrf):
    with app.app_context():
        add_base_data()
    make_order(client, csrf)
    with app.app_context():
        db = get_db()
        db.execute("UPDATE products SET price_cents=99900 WHERE id=1")
        db.commit()
        old_item = db.execute("SELECT id FROM order_items WHERE order_id=1 AND product_id=1").fetchone()[0]
    response = client.post("/orders/1/items", data={
        "_csrf_token": csrf,
        "item_id[]": [str(old_item), ""],
        "product_id[]": ["1", "2"],
        "quantity[]": ["3", "2"],
    }, follow_redirects=True)
    assert response.status_code == 200
    with app.app_context():
        rows = get_db().execute("SELECT product_id,quantity,price_cents FROM order_items WHERE order_id=1 ORDER BY product_id").fetchall()
        assert [(r[0],r[1],r[2]) for r in rows] == [(1,3,50000),(2,2,30000)]
        get_db().execute("UPDATE orders SET status='Подтверждён' WHERE id=1")
        get_db().commit()
    client.post("/orders/1/items", data={
        "_csrf_token": csrf, "item_id[]": [str(old_item)],
        "product_id[]": ["1"], "quantity[]": ["4"],
    })
    with app.app_context():
        assert get_db().execute("SELECT SUM(quantity) FROM order_items WHERE order_id=1").fetchone()[0] == 5


def test_status_rules_and_payment_history(client, csrf):
    with app.app_context():
        add_base_data()
    make_order(client, csrf, address="")
    # Can't ship a confirmed order without address.
    client.post("/orders/1/status", data={"_csrf_token": csrf, "status": "Подтверждён"})
    client.post("/orders/1/status", data={"_csrf_token": csrf, "status": "Отправлен"})
    with app.app_context():
        assert get_db().execute("SELECT status FROM orders WHERE id=1").fetchone()[0] == "Подтверждён"
    # Complete requires payment.
    client.post("/orders/1/status", data={"_csrf_token": csrf, "status": "Отправлен"})
    client.post("/orders/1/status", data={"_csrf_token": csrf, "status": "Завершён"})
    with app.app_context():
        assert get_db().execute("SELECT status FROM orders WHERE id=1").fetchone()[0] == "Подтверждён"
    # Set address, ship, then pay and complete.
    client.post("/orders/1/address", data={"_csrf_token": csrf, "address": "Тестовая улица, 1"})
    client.post("/orders/1/status", data={"_csrf_token": csrf, "status": "Отправлен"})
    client.post("/orders/1/payment", data={"_csrf_token": csrf, "payment": "Оплачен"})
    client.post("/orders/1/status", data={"_csrf_token": csrf, "status": "Завершён"})
    with app.app_context():
        assert get_db().execute("SELECT status FROM orders WHERE id=1").fetchone()[0] == "Завершён"
        history_count = get_db().execute("SELECT COUNT(*) FROM order_history WHERE order_id=1").fetchone()[0]
        assert history_count >= 5


def test_paid_cancellation_requires_manual_refund_note(client, csrf):
    with app.app_context():
        add_base_data()
    make_order(client, csrf)
    client.post("/orders/1/payment", data={"_csrf_token": csrf, "payment": "Оплачен"})
    client.post("/orders/1/status", data={"_csrf_token": csrf, "status": "Отменён"})
    response = client.get("/orders/1")
    assert "Требуется ручной возврат" in response.get_data(as_text=True)
    with app.app_context():
        assert get_db().execute("SELECT status FROM orders WHERE id=1").fetchone()[0] == "Отменён"


def test_search_filters_dates_and_totals(client, csrf):
    with app.app_context():
        add_base_data()
    make_order(client, csrf)
    assert b"ORD-" in client.get("/?q=%D0%A2%D0%B5%D1%81%D1%82%D0%BE%D0%B2%D1%8B%D0%B9").data
    assert b"ORD-" in client.get("/?status=%D0%9D%D0%BE%D0%B2%D1%8B%D0%B9").data
    assert b"ORD-" in client.get("/?payment=%D0%9D%D0%B5+%D0%BE%D0%BF%D0%BB%D0%B0%D1%87%D0%B5%D0%BD").data


def test_invalid_order_does_not_create_partial_records(client, csrf):
    with app.app_context():
        add_base_data()
    response = client.post("/orders/new", data={
        "_csrf_token": csrf, "customer_id": "1",
        "product_id[]": ["1"], "quantity[]": ["0"],
    }, follow_redirects=True)
    assert "Количество" in response.get_data(as_text=True)
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0
        assert get_db().execute("SELECT COUNT(*) FROM order_items").fetchone()[0] == 0


def test_product_and_customer_edit_pages(client, csrf):
    with app.app_context():
        add_base_data()
    response = client.post("/products/1/edit", data={
        "_csrf_token": csrf, "sku": "T-500", "name": "Обновлённый товар", "price": "500.50", "active": "on",
    }, follow_redirects=True)
    assert response.status_code == 200
    assert "Обновлённый товар" in response.get_data(as_text=True)
    response = client.post("/customers/1/edit", data={
        "_csrf_token": csrf, "name": "Новое имя", "phone": "+70000000000", "email": "new@example.test",
    }, follow_redirects=True)
    assert response.status_code == 200
    assert "Новое имя" in response.get_data(as_text=True)


def test_demo_seed_is_complete_and_idempotent(client):
    from seed import seed_demo_data
    first = seed_demo_data()
    second = seed_demo_data()
    assert first == {"products": 10, "customers": 8, "orders": 15}
    assert second == first
    with app.app_context():
        db = get_db()
        paid_cancelled = db.execute("SELECT COUNT(*) FROM orders WHERE number LIKE 'DEMO-%' AND status='Отменён' AND payment_status='Оплачен'").fetchone()[0]
        assert paid_cancelled == 1
        assert db.execute("SELECT COUNT(*) FROM orders WHERE number LIKE 'DEMO-%'").fetchone()[0] == 15
