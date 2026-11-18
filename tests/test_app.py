import io
import os
import re
import sqlite3
import tempfile
import unittest

from werkzeug.security import generate_password_hash

from app import create_app


class MarketAppTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database = os.path.join(self.temp_dir.name, "market-test.sqlite")
        self.app = create_app(
            {
                "TESTING": True,
                "SECRET_KEY": "test-key",
                "DATABASE": self.database,
                "UPLOAD_FOLDER": os.path.join(self.temp_dir.name, "uploads"),
            }
        )
        self.client = self.app.test_client()

    def tearDown(self):
        self.temp_dir.cleanup()

    def csrf_token(self, client, path):
        response = client.get(path)
        match = re.search(rb'name="csrf_token" value="([^"]+)"', response.data)
        self.assertIsNotNone(match)
        return match.group(1).decode()

    def create_account(self, client, role, email):
        token = self.csrf_token(client, "/signup")
        return client.post(
            "/signup",
            data={
                "csrf_token": token,
                "name": role.title(),
                "email": email,
                "role": role,
                "password": "securepass1",
                "confirm_password": "securepass1",
            },
            follow_redirects=True,
        )

    def create_admin(self):
        connection = sqlite3.connect(self.database)
        connection.execute(
            "INSERT INTO users (name, email, password_hash, role) VALUES (?, ?, ?, ?)",
            ("Market Admin", "admin@example.com", generate_password_hash("securepass1"), "admin"),
        )
        connection.commit()
        connection.close()

    def test_shopper_and_vendor_use_the_shared_login(self):
        shopper = self.app.test_client()
        response = self.create_account(shopper, "user", "shopper@example.com")
        self.assertIn(b"Products to love", response.data)
        self.assertIn(b"role-user", response.data)
        self.assertIn(b">Shopper</span>", response.data)
        self.assertIn(b'href="/marketplace"', response.data)
        self.assertIn(b'href="/cart"', response.data)
        self.assertEqual(shopper.get("/admin").status_code, 403)
        self.assertEqual(shopper.get("/vendor").status_code, 403)

        vendor = self.app.test_client()
        response = self.create_account(vendor, "vendor", "vendor@example.com")
        self.assertIn(b"Products to love", response.data)
        self.assertIn(b"role-vendor", response.data)
        self.assertIn(b">Vendor</span>", response.data)
        self.assertEqual(vendor.get("/vendor").status_code, 200)

        shop_owner = self.app.test_client()
        response = self.create_account(
            shop_owner, "shop", "shop-owner-signup@example.com"
        )
        self.assertIn(b">Shop owner</span>", response.data)
        self.assertEqual(shop_owner.get("/vendor").status_code, 200)

        token = self.csrf_token(vendor, "/vendor")
        vendor.post("/logout", data={"csrf_token": token})
        response = vendor.post(
            "/login",
            data={
                "csrf_token": self.csrf_token(vendor, "/login"),
                "email": "vendor@example.com",
                "password": "securepass1",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Products to love", response.data)
        self.assertEqual(vendor.get("/vendor").status_code, 200)

    def test_public_signup_shows_public_roles_but_rejects_admin(self):
        guest = self.app.test_client()
        signup_page = guest.get("/signup")
        for option in (
            b'value="user"',
            b'value="vendor"',
            b'value="shop"',
            b'value="admin" disabled',
        ):
            self.assertIn(option, signup_page.data)
        self.assertNotIn(b'value="driver"', signup_page.data)

        response = guest.post(
            "/signup",
            data={
                "csrf_token": self.csrf_token(guest, "/signup"),
                "name": "Public Admin",
                "email": "public-admin@example.com",
                "role": "admin",
                "password": "securepass1",
                "confirm_password": "securepass1",
            },
        )
        self.assertIn(b"Choose a valid account type.", response.data)
        connection = sqlite3.connect(self.database)
        self.assertIsNone(
            connection.execute(
                "SELECT id FROM users WHERE email = 'public-admin@example.com'"
            ).fetchone()
        )
        response = guest.post(
            "/signup",
            data={
                "csrf_token": self.csrf_token(guest, "/signup"),
                "name": "Public Driver",
                "email": "public-driver@example.com",
                "role": "driver",
                "password": "securepass1",
                "confirm_password": "securepass1",
            },
        )
        self.assertIn(b"Choose a valid account type.", response.data)
        self.assertIsNone(
            connection.execute(
                "SELECT id FROM users WHERE email = 'public-driver@example.com'"
            ).fetchone()
        )
        connection.close()

    def test_vendor_shop_and_product_appear_in_shopper_catalog(self):
        vendor = self.app.test_client()
        self.create_account(vendor, "vendor", "maker@example.com")

        response = vendor.post(
            "/vendor/shop/new",
            data={
                "csrf_token": self.csrf_token(vendor, "/vendor/shop/new"),
                "name": "Cedar Studio",
                "mobile_number": "+1 (555) 123-4567",
                "description": "Small-batch home goods.",
                "banner_url": "https://example.com/shop.jpg",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Cedar Studio", response.data)
        edit_shop = vendor.get("/shops/1/edit")
        self.assertIn(b'name="mobile_number" maxlength="30" value="+1 (555) 123-4567"', edit_shop.data)

        response = vendor.post(
            "/shops/1/edit",
            data={
                "csrf_token": self.csrf_token(vendor, "/shops/1/edit"),
                "name": "Cedar Studio",
                "mobile_number": "+1 (555) 987-6543",
                "description": "Small-batch home goods.",
                "banner_url": "https://example.com/shop.jpg",
                "logo_url": "",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Cedar Studio", response.data)

        response = vendor.post(
            "/products/new",
            data={
                "csrf_token": self.csrf_token(vendor, "/vendor"),
                "shop_id": "1",
                "name": "Oak bowl",
                "description": "Hand-turned oak serving bowl.",
                "category": "Home",
                "price": "28.50",
                "image_url": "https://example.com/bowl.jpg",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Oak bowl", response.data)
        self.assertIn(b'href="/products/1"', response.data)
        self.assertIn(b"Oak bowl", vendor.get("/products/1").data)
        guest = self.app.test_client()
        self.assertEqual(guest.get("/").location, "/login")
        catalog = guest.get("/marketplace")
        self.assertEqual(catalog.location, "/login")
        self.assertEqual(guest.get("/shops/1").location, "/login")
        self.assertEqual(guest.get("/products/1").location, "/login")
        vendor.post(
            "/cart/add/1",
            data={
                "csrf_token": self.csrf_token(vendor, "/products/1"),
                "quantity": "1",
            },
        )
        self.assertIn(b"Oak bowl", vendor.get("/cart").data)

        shopper = self.app.test_client()
        self.create_account(shopper, "user", "buyer@example.com")
        catalog = shopper.get("/marketplace")
        self.assertIn(b"Cedar Studio", catalog.data)
        self.assertIn(b"Oak bowl", catalog.data)
        self.assertIn(b"/static/market-hero.svg", catalog.data)
        hero_image = shopper.get("/static/market-hero.svg")
        try:
            self.assertEqual(hero_image.status_code, 200)
            self.assertEqual(hero_image.mimetype, "image/svg+xml")
        finally:
            hero_image.close()
        self.assertIn(b'data-product-search-input', catalog.data)
        self.assertIn(b'data-product-card', catalog.data)
        self.assertIn(b'data-product-search-empty', catalog.data)
        self.assertLess(
            catalog.data.index(b'data-product-search-input'),
            catalog.data.index(b'<main'),
        )
        self.assertIn(b"$28.50", catalog.data)
        self.assertIn(b'href="/shops/1"', catalog.data)
        self.assertIn(b'href="/products/1"', catalog.data)
        shop_detail = shopper.get("/shops/1")
        self.assertEqual(shop_detail.status_code, 200)
        self.assertIn(b"Small-batch home goods.", shop_detail.data)
        self.assertNotIn(b'href="tel:+15559876543"', shop_detail.data)
        self.assertNotIn(b"+1 (555) 987-6543", shop_detail.data)
        self.assertIn(b"Oak bowl", shop_detail.data)
        self.assertIn(b'href="/products/1"', shop_detail.data)
        self.assertEqual(shopper.get("/shops/999").status_code, 404)
        detail = shopper.get("/products/1")
        self.assertIn(b"Hand-turned oak serving bowl.", detail.data)
        self.assertIn(b"Cedar Studio", detail.data)
        self.assertIn(b'href="tel:+15559876543"', detail.data)
        self.assertIn(b"Call +1 (555) 987-6543", detail.data)
        self.assertIn(b"data-unit-price-cents=\"2850\"", detail.data)
        self.assertIn(b"Total price:", detail.data)
        self.assertIn(b"$28.50", detail.data)
        self.assertEqual(shopper.get("/products/1/edit").status_code, 403)
        self.assertNotIn(b"Oak bowl", shopper.get("/cart").data)

        response = shopper.post(
            "/cart/add/1",
            data={
                "csrf_token": self.csrf_token(shopper, "/products/1"),
                "quantity": "2",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Added to your cart.", response.data)
        cart = shopper.get("/cart")
        self.assertIn(b"Oak bowl", cart.data)
        self.assertIn(b"$57.00", cart.data)

        response = shopper.post(
            "/cart/1/update",
            data={
                "csrf_token": self.csrf_token(shopper, "/cart"),
                "quantity": "3",
            },
            follow_redirects=True,
        )
        self.assertIn(b"$85.50", response.data)
        response = shopper.post(
            "/cart/1/remove",
            data={"csrf_token": self.csrf_token(shopper, "/cart")},
            follow_redirects=True,
        )
        self.assertIn(b"Your cart is waiting", response.data)

    def test_checkout_creates_order_and_downloadable_invoice(self):
        vendor = self.app.test_client()
        self.create_account(vendor, "vendor", "invoice-vendor@example.com")
        vendor.post(
            "/vendor/shop/new",
            data={
                "csrf_token": self.csrf_token(vendor, "/vendor/shop/new"),
                "name": "Invoice Shop",
                "mobile_number": "+1 (555) 222-3333",
                "description": "",
                "banner_url": "",
            },
        )
        vendor.post(
            "/products/new",
            data={
                "csrf_token": self.csrf_token(vendor, "/vendor"),
                "shop_id": "1",
                "name": "Invoice Bowl",
                "description": "",
                "category": "Home",
                "price": "12.50",
                "image_url": "",
            },
        )

        shopper = self.app.test_client()
        self.create_account(shopper, "user", "invoice-buyer@example.com")
        shopper.post(
            "/cart/add/1",
            data={
                "csrf_token": self.csrf_token(shopper, "/products/1"),
                "quantity": "2",
            },
        )
        self.assertIn(b"Place order", shopper.get("/cart").data)

        confirmation = shopper.post(
            "/cart/checkout",
            data={"csrf_token": self.csrf_token(shopper, "/cart")},
            follow_redirects=True,
        )
        self.assertIn(b"Order ML-000001", confirmation.data)
        self.assertIn(b"Download invoice PDF", confirmation.data)
        self.assertIn(b"Awaiting driver", confirmation.data)
        self.assertIn(b"$25.00", confirmation.data)
        self.assertIn(b"Your cart is waiting", shopper.get("/cart").data)

        connection = sqlite3.connect(self.database)
        connection.execute(
            "UPDATE shops SET mobile_number = ? WHERE id = 1",
            ("+1 (555) 999-0000",),
        )
        connection.commit()
        connection.close()

        invoice = shopper.get("/orders/1/invoice.pdf")
        self.assertEqual(invoice.status_code, 200)
        self.assertEqual(invoice.mimetype, "application/pdf")
        self.assertEqual(
            invoice.headers["Content-Disposition"],
            'attachment; filename=invoice-ML-000001.pdf',
        )
        self.assertTrue(invoice.data.startswith(b"%PDF-"))
        self.assertIn(b"Invoice Bowl", invoice.data)
        self.assertIn(b"Contact: +1 \\(555\\) 222-3333", invoice.data)
        self.assertNotIn(b"+1 \\(555\\) 999-0000", invoice.data)
        self.assertIn(b"$25.00", invoice.data)

        connection = sqlite3.connect(self.database)
        self.assertEqual(
            connection.execute("SELECT COUNT(*) FROM orders").fetchone()[0], 1
        )
        self.assertEqual(
            connection.execute("SELECT quantity FROM order_items").fetchone()[0], 2
        )
        connection.close()

        another_shopper = self.app.test_client()
        self.create_account(another_shopper, "user", "another-buyer@example.com")
        self.assertEqual(another_shopper.get("/orders/1").status_code, 404)
        self.assertEqual(another_shopper.get("/orders/1/invoice.pdf").status_code, 404)

        shopper.post(
            "/cart/add/1",
            data={
                "csrf_token": self.csrf_token(shopper, "/products/1"),
                "quantity": "1",
            },
        )
        connection = sqlite3.connect(self.database)
        connection.execute("UPDATE products SET is_available = 0 WHERE id = 1")
        connection.commit()
        connection.close()
        cart_page = shopper.get("/cart")
        self.assertNotIn(b"Place order", cart_page.data)
        rejected_order = shopper.post(
            "/cart/checkout",
            data={"csrf_token": self.csrf_token(shopper, "/cart")},
            follow_redirects=True,
        )
        self.assertIn(b"Remove unavailable items before placing your order.", rejected_order.data)
        self.assertIn(b"Invoice Bowl", shopper.get("/cart").data)
        connection = sqlite3.connect(self.database)
        self.assertEqual(
            connection.execute("SELECT COUNT(*) FROM orders").fetchone()[0], 1
        )
        connection.close()

    def test_shop_owner_and_admin_can_toggle_product_availability(self):
        vendor = self.app.test_client()
        self.create_account(vendor, "vendor", "availability-maker@example.com")
        vendor.post(
            "/vendor/shop/new",
            data={
                "csrf_token": self.csrf_token(vendor, "/vendor/shop/new"),
                "name": "Availability Shop",
                "description": "",
                "banner_url": "",
            },
        )
        vendor.post(
            "/products/new",
            data={
                "csrf_token": self.csrf_token(vendor, "/vendor"),
                "shop_id": "1",
                "name": "Availability item",
                "description": "",
                "category": "Home",
                "price": "12.00",
                "image_url": "",
            },
        )
        response = vendor.post(
            "/products/1/edit",
            data={
                "csrf_token": self.csrf_token(vendor, "/products/1/edit"),
                "shop_id": "1",
                "name": "Availability item",
                "description": "",
                "category": "Home",
                "price": "12.00",
                "image_url": "",
                "is_available": "0",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Unavailable", response.data)
        self.assertIn(b"product-row-unavailable", response.data)
        self.assertIn(b"availability-unavailable", response.data)

        shopper = self.app.test_client()
        self.create_account(shopper, "user", "availability-buyer@example.com")
        catalog = shopper.get("/marketplace")
        self.assertIn(b"product-card-unavailable", catalog.data)
        self.assertIn(b"Unavailable", catalog.data)
        detail = shopper.get("/products/1")
        self.assertIn(b"availability-unavailable", detail.data)
        self.assertIn(b"This product is currently unavailable.", detail.data)
        self.assertNotIn(b"Add to cart", detail.data)
        shop_detail = shopper.get("/shops/1")
        self.assertIn(b"product-card-unavailable", shop_detail.data)
        self.assertIn(b"Unavailable", shop_detail.data)
        response = shopper.post(
            "/cart/add/1",
            data={
                "csrf_token": self.csrf_token(shopper, "/products/1"),
                "quantity": "1",
            },
            follow_redirects=True,
        )
        self.assertIn(b"This product is currently unavailable.", response.data)
        self.assertNotIn(b"Availability item", shopper.get("/cart").data)
        connection = sqlite3.connect(self.database)
        shopper_id = connection.execute(
            "SELECT id FROM users WHERE email = 'availability-buyer@example.com'"
        ).fetchone()[0]
        connection.execute(
            "INSERT INTO cart_items (user_id, product_id, quantity) VALUES (?, 1, 1)",
            (shopper_id,),
        )
        connection.commit()
        connection.close()
        cart = shopper.get("/cart")
        self.assertIn(b"availability-unavailable", cart.data)
        response = shopper.post(
            "/cart/1/update",
            data={
                "csrf_token": self.csrf_token(shopper, "/cart"),
                "quantity": "2",
            },
            follow_redirects=True,
        )
        self.assertIn(b"This product is currently unavailable.", response.data)

        self.create_admin()
        admin = self.app.test_client()
        admin.post(
            "/login",
            data={
                "csrf_token": self.csrf_token(admin, "/login"),
                "email": "admin@example.com",
                "password": "securepass1",
            },
        )
        response = admin.post(
            "/products/1/edit",
            data={
                "csrf_token": self.csrf_token(admin, "/products/1/edit"),
                "shop_id": "1",
                "name": "Availability item",
                "description": "",
                "category": "Home",
                "price": "12.00",
                "image_url": "",
                "is_available": "1",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Available", response.data)
        self.assertIn(b"availability-available", response.data)
        detail = shopper.get("/products/1")
        self.assertIn(b"availability-available", detail.data)
        self.assertIn(b"Add to cart", detail.data)

    def test_admin_can_disable_shop_and_hide_its_products(self):
        vendor = self.app.test_client()
        self.create_account(vendor, "vendor", "shop-status-owner@example.com")
        vendor.post(
            "/vendor/shop/new",
            data={
                "csrf_token": self.csrf_token(vendor, "/vendor/shop/new"),
                "name": "Hidden Shop",
                "description": "",
                "banner_url": "",
            },
        )
        vendor.post(
            "/products/new",
            data={
                "csrf_token": self.csrf_token(vendor, "/vendor"),
                "shop_id": "1",
                "name": "Hidden product",
                "description": "",
                "category": "Home",
                "price": "10.00",
                "image_url": "",
            },
        )
        self.create_admin()
        admin = self.app.test_client()
        admin.post(
            "/login",
            data={
                "csrf_token": self.csrf_token(admin, "/login"),
                "email": "admin@example.com",
                "password": "securepass1",
            },
        )
        shops_page = admin.get("/admin/shops")
        self.assertIn(b"Disable shop", shops_page.data)
        self.assertIn(b'data-sortable-table', shops_page.data)
        self.assertIn(b'>Shop <span aria-hidden="true">', shops_page.data)
        self.assertEqual(
            vendor.post(
                "/admin/shops/1/toggle",
                data={"csrf_token": self.csrf_token(vendor, "/vendor")},
            ).status_code,
            403,
        )
        response = admin.post(
            "/admin/shops/1/toggle",
            data={"csrf_token": self.csrf_token(admin, "/admin/shops")},
            follow_redirects=True,
        )
        self.assertIn(b"Shop disabled.", response.data)
        self.assertIn(b"Enable shop", response.data)
        self.assertIn(b"shop-status-disabled", response.data)
        admin_detail = admin.get("/products/1")
        self.assertEqual(admin_detail.status_code, 200)
        self.assertIn(b"Shop disabled", admin_detail.data)
        self.assertNotIn(b"Add to cart", admin_detail.data)

        shopper = self.app.test_client()
        self.create_account(shopper, "user", "disabled-shop-shopper@example.com")
        self.assertNotIn(b"Hidden Shop", shopper.get("/marketplace").data)
        self.assertNotIn(b"Hidden product", shopper.get("/marketplace").data)
        self.assertEqual(shopper.get("/shops/1").status_code, 404)
        self.assertEqual(shopper.get("/products/1").status_code, 404)
        response = shopper.post(
            "/cart/add/1",
            data={
                "csrf_token": self.csrf_token(shopper, "/marketplace"),
                "quantity": "1",
            },
            follow_redirects=True,
        )
        self.assertIn(b"This shop is currently unavailable.", response.data)
        self.assertIn(b"shop-status-disabled", vendor.get("/vendor").data)

        response = admin.post(
            "/admin/shops/1/toggle",
            data={"csrf_token": self.csrf_token(admin, "/admin/shops")},
            follow_redirects=True,
        )
        self.assertIn(b"Shop enabled.", response.data)
        self.assertIn(b"Hidden Shop", shopper.get("/marketplace").data)
        self.assertIn(b"Hidden product", shopper.get("/marketplace").data)

    def test_admin_can_edit_disable_enable_and_delete_users(self):
        user = self.app.test_client()
        self.create_account(user, "user", "managed@example.com")
        self.create_admin()
        admin = self.app.test_client()
        admin.post(
            "/login",
            data={
                "csrf_token": self.csrf_token(admin, "/login"),
                "email": "admin@example.com",
                "password": "securepass1",
            },
        )

        dashboard = admin.get("/admin/users")
        self.assertIn(b"ACCOUNT ACCESS", dashboard.data)
        self.assertIn(b"managed@example.com", dashboard.data)
        self.assertIn(b"Disable", dashboard.data)
        self.assertIn(b'data-sortable-table', dashboard.data)
        self.assertIn(b'data-sort-value="managed@example.com"', dashboard.data)
        connection = sqlite3.connect(self.database)
        user_id = connection.execute(
            "SELECT id FROM users WHERE email = 'managed@example.com'"
        ).fetchone()[0]
        connection.close()
        edit_form = admin.get("/admin/users/%s/edit" % user_id)
        for role in (
            b'value="user"',
            b'value="vendor"',
            b'value="shop"',
            b'value="driver"',
            b'value="admin"',
        ):
            self.assertIn(role, edit_form.data)

        response = admin.post(
            "/admin/users/%s/edit" % user_id,
            data={
                "csrf_token": self.csrf_token(admin, "/admin/users/%s/edit" % user_id),
                "name": "Managed Vendor",
                "email": "managed-vendor@example.com",
                "role": "vendor",
                "new_password": "updatedpass2",
                "confirm_password": "updatedpass2",
            },
            follow_redirects=True,
        )
        self.assertIn(b"User updated.", response.data)
        self.assertIn(b"managed-vendor@example.com", response.data)
        connection = sqlite3.connect(self.database)
        self.assertEqual(
            connection.execute(
                "SELECT name, role FROM users WHERE id = ?", (user_id,)
            ).fetchone(),
            ("Managed Vendor", "vendor"),
        )
        connection.close()

        response = admin.post(
            "/admin/users/%s/toggle" % user_id,
            data={"csrf_token": self.csrf_token(admin, "/admin/users")},
            follow_redirects=True,
        )
        self.assertIn(b"User disabled.", response.data)
        response = user.get("/marketplace", follow_redirects=True)
        self.assertIn(b"Your account has been disabled.", response.data)
        self.assertIn(b'name="email"', response.data)
        disabled_login = self.app.test_client()
        response = disabled_login.post(
            "/login",
            data={
                "csrf_token": self.csrf_token(disabled_login, "/login"),
                "email": "managed-vendor@example.com",
                "password": "updatedpass2",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Your account has been disabled.", response.data)

        response = admin.post(
            "/admin/users/%s/toggle" % user_id,
            data={"csrf_token": self.csrf_token(admin, "/admin/users")},
            follow_redirects=True,
        )
        self.assertIn(b"User enabled.", response.data)
        login = self.app.test_client()
        response = login.post(
            "/login",
            data={
                "csrf_token": self.csrf_token(login, "/login"),
                "email": "managed-vendor@example.com",
                "password": "updatedpass2",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Products to love", response.data)

        response = admin.post(
            "/admin/users/%s/delete" % user_id,
            data={"csrf_token": self.csrf_token(admin, "/admin/users")},
            follow_redirects=True,
        )
        self.assertIn(b"User deleted.", response.data)
        connection = sqlite3.connect(self.database)
        self.assertIsNone(
            connection.execute("SELECT id FROM users WHERE id = ?", (user_id,)).fetchone()
        )
        connection.close()

    def test_admin_can_create_users_with_validated_credentials(self):
        self.create_admin()
        admin = self.app.test_client()
        admin.post(
            "/login",
            data={
                "csrf_token": self.csrf_token(admin, "/login"),
                "email": "admin@example.com",
                "password": "securepass1",
            },
        )

        users_page = admin.get("/admin/users")
        self.assertIn(b"Add user", users_page.data)
        form = admin.get("/admin/users/new")
        self.assertEqual(form.status_code, 200)
        self.assertIn(b'name="new_password"', form.data)
        self.assertIn(b'autocomplete="new-password" required', form.data)
        for role in (
            b'value="user"',
            b'value="vendor"',
            b'value="shop"',
            b'value="driver"',
            b'value="admin"',
        ):
            self.assertIn(role, form.data)

        response = admin.post(
            "/admin/users/new",
            data={
                "csrf_token": self.csrf_token(admin, "/admin/users/new"),
                "name": "New Vendor",
                "email": "new-vendor@example.com",
                "role": "vendor",
                "new_password": "short",
                "confirm_password": "short",
            },
        )
        self.assertIn(b"Password must be at least 8 characters", response.data)

        response = admin.post(
            "/admin/users/new",
            data={
                "csrf_token": self.csrf_token(admin, "/admin/users/new"),
                "name": "New Vendor",
                "email": "new-vendor@example.com",
                "role": "vendor",
                "new_password": "vendorpass2",
                "confirm_password": "vendorpass2",
            },
            follow_redirects=True,
        )
        self.assertIn(b"User created.", response.data)
        self.assertIn(b"new-vendor@example.com", response.data)
        self.assertEqual(admin.get("/admin/users").status_code, 200)

        connection = sqlite3.connect(self.database)
        self.assertEqual(
            connection.execute(
                "SELECT role, is_enabled FROM users WHERE email = ?",
                ("new-vendor@example.com",),
            ).fetchone(),
            ("vendor", 1),
        )
        connection.close()

        response = admin.post(
            "/admin/users/new",
            data={
                "csrf_token": self.csrf_token(admin, "/admin/users/new"),
                "name": "Duplicate Vendor",
                "email": "NEW-VENDOR@example.com",
                "role": "vendor",
                "new_password": "vendorpass2",
                "confirm_password": "vendorpass2",
            },
        )
        self.assertIn(b"An account with that email already exists.", response.data)

        new_user = self.app.test_client()
        response = new_user.post(
            "/login",
            data={
                "csrf_token": self.csrf_token(new_user, "/login"),
                "email": "new-vendor@example.com",
                "password": "vendorpass2",
            },
            follow_redirects=True,
        )
        self.assertIn(b">Vendor</span>", response.data)
        self.assertEqual(new_user.get("/vendor").status_code, 200)

        response = admin.post(
            "/admin/users/new",
            data={
                "csrf_token": self.csrf_token(admin, "/admin/users/new"),
                "name": "Shop Owner",
                "email": "shop-owner@example.com",
                "role": "shop",
                "new_password": "shoppass2",
                "confirm_password": "shoppass2",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Shop Owner", response.data)
        connection = sqlite3.connect(self.database)
        self.assertEqual(
            connection.execute(
                "SELECT role FROM users WHERE email = 'shop-owner@example.com'"
            ).fetchone(),
            ("shop",),
        )
        connection.close()

    def test_admin_can_create_and_manage_driver_accounts(self):
        self.create_admin()
        admin = self.app.test_client()
        admin.post(
            "/login",
            data={
                "csrf_token": self.csrf_token(admin, "/login"),
                "email": "admin@example.com",
                "password": "securepass1",
            },
        )

        dashboard = admin.get("/admin")
        self.assertIn(b"Drivers", dashboard.data)
        self.assertIn(b"Drivers \xc2\xb7 0", dashboard.data)
        drivers_page = admin.get("/admin/drivers")
        self.assertIn(b"Add driver", drivers_page.data)
        self.assertIn(b"No drivers yet.", drivers_page.data)

        form = admin.get("/admin/drivers/new")
        self.assertEqual(form.status_code, 200)
        self.assertIn(b"Add driver", form.data)
        self.assertIn(b'Account type: Driver', form.data)
        response = admin.post(
            "/admin/drivers/new",
            data={
                "csrf_token": self.csrf_token(admin, "/admin/drivers/new"),
                "name": "Delivery Driver",
                "email": "driver@example.com",
                "role": "admin",
                "new_password": "driverpass2",
                "confirm_password": "driverpass2",
            },
        )
        self.assertIn(b"Choose a valid account type.", response.data)

        response = admin.post(
            "/admin/drivers/new",
            data={
                "csrf_token": self.csrf_token(admin, "/admin/drivers/new"),
                "name": "Delivery Driver",
                "email": "driver@example.com",
                "role": "driver",
                "new_password": "driverpass2",
                "confirm_password": "driverpass2",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Driver created.", response.data)
        self.assertIn(b"driver@example.com", response.data)
        self.assertIn(b"Edit", response.data)

        connection = sqlite3.connect(self.database)
        driver_id = connection.execute(
            "SELECT id FROM users WHERE email = 'driver@example.com'"
        ).fetchone()[0]
        self.assertEqual(
            connection.execute(
                "SELECT role, is_enabled FROM users WHERE id = ?", (driver_id,)
            ).fetchone(),
            ("driver", 1),
        )
        connection.close()
        self.assertIn(b"Driver", admin.get("/admin/users").data)

        driver = self.app.test_client()
        response = driver.post(
            "/login",
            data={
                "csrf_token": self.csrf_token(driver, "/login"),
                "email": "driver@example.com",
                "password": "driverpass2",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Driver home", response.data)
        self.assertEqual(driver.get("/marketplace").status_code, 403)
        self.assertEqual(driver.get("/admin/drivers").status_code, 403)
        profile = driver.get("/driver/profile")
        self.assertIn(b'value="driver@example.com"', profile.data)
        response = driver.post(
            "/driver/profile",
            data={
                "csrf_token": self.csrf_token(driver, "/driver/profile"),
                "name": "Updated Driver",
                "email": "updated-driver@example.com",
                "new_password": "updatedpass3",
                "confirm_password": "updatedpass3",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Profile updated.", response.data)
        self.assertIn(b"Updated Driver", driver.get("/driver").data)
        updated_driver = self.app.test_client()
        response = updated_driver.post(
            "/login",
            data={
                "csrf_token": self.csrf_token(updated_driver, "/login"),
                "email": "updated-driver@example.com",
                "password": "updatedpass3",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Driver home", response.data)
        response = driver.post(
            "/logout",
            data={"csrf_token": self.csrf_token(driver, "/driver/profile")},
        )
        self.assertEqual(response.status_code, 302)

    def test_delivery_assignment_and_driver_status_updates(self):
        self.create_admin()
        admin = self.app.test_client()
        admin.post(
            "/login",
            data={
                "csrf_token": self.csrf_token(admin, "/login"),
                "email": "admin@example.com",
                "password": "securepass1",
            },
        )

        owners = []
        product_ids = []
        for number in (1, 2):
            owner = self.app.test_client()
            self.create_account(
                owner, "vendor", "delivery-owner-%s@example.com" % number
            )
            owner.post(
                "/vendor/shop/new",
                data={
                    "csrf_token": self.csrf_token(owner, "/vendor/shop/new"),
                    "name": "Delivery Shop %s" % number,
                    "description": "",
                    "banner_url": "",
                },
            )
            owner.post(
                "/products/new",
                data={
                    "csrf_token": self.csrf_token(owner, "/vendor"),
                    "shop_id": str(number),
                    "name": "Delivery Product %s" % number,
                    "description": "",
                    "category": "Home",
                    "price": "10.00",
                    "image_url": "",
                },
            )
            owners.append(owner)
            product_ids.append(number)

        driver_response = admin.post(
            "/admin/drivers/new",
            data={
                "csrf_token": self.csrf_token(admin, "/admin/drivers/new"),
                "name": "Assigned Driver",
                "email": "assigned-driver@example.com",
                "role": "driver",
                "new_password": "driverpass2",
                "confirm_password": "driverpass2",
            },
        )
        self.assertEqual(driver_response.status_code, 302)
        connection = sqlite3.connect(self.database)
        driver_id = connection.execute(
            "SELECT id FROM users WHERE email = 'assigned-driver@example.com'"
        ).fetchone()[0]
        connection.close()

        shopper = self.app.test_client()
        self.create_account(shopper, "user", "delivery-buyer@example.com")
        for product_id in product_ids:
            shopper.post(
                "/cart/add/%s" % product_id,
                data={
                    "csrf_token": self.csrf_token(
                        shopper, "/products/%s" % product_id
                    ),
                    "quantity": "1",
                },
            )
        first_order = shopper.post(
            "/cart/checkout",
            data={"csrf_token": self.csrf_token(shopper, "/cart")},
            follow_redirects=True,
        )
        self.assertIn(b"Assigned", first_order.data)

        shopper.post(
            "/cart/add/2",
            data={
                "csrf_token": self.csrf_token(shopper, "/products/2"),
                "quantity": "1",
            },
        )
        shopper.post(
            "/cart/checkout",
            data={"csrf_token": self.csrf_token(shopper, "/cart")},
        )

        owner_deliveries = owners[0].get("/vendor/deliveries")
        self.assertIn(b"Delivery Product 1", owner_deliveries.data)
        self.assertNotIn(b"Delivery Product 2", owner_deliveries.data)
        assignment_data = {
            "csrf_token": self.csrf_token(owners[0], "/vendor/deliveries"),
            "driver_id": str(driver_id),
        }
        response = owners[0].post(
            "/orders/1/assign-driver", data=assignment_data, follow_redirects=True
        )
        self.assertIn(b"Driver assignment updated.", response.data)
        response = owners[0].post(
            "/orders/2/assign-driver",
            data=assignment_data,
        )
        self.assertEqual(response.status_code, 404)

        response = admin.post(
            "/orders/2/assign-driver",
            data={
                "csrf_token": self.csrf_token(admin, "/admin/deliveries"),
                "driver_id": str(driver_id),
            },
            follow_redirects=True,
        )
        self.assertIn(b"Driver assignment updated.", response.data)
        self.assertIn(b"ORDER ML-000001", admin.get("/admin/deliveries").data)

        driver = self.app.test_client()
        driver.post(
            "/login",
            data={
                "csrf_token": self.csrf_token(driver, "/login"),
                "email": "assigned-driver@example.com",
                "password": "driverpass2",
            },
            follow_redirects=True,
        )
        driver_home = driver.get("/driver/orders")
        self.assertIn(b"Delivery Product 1", driver_home.data)
        self.assertIn(b"Delivery Product 2", driver_home.data)
        invalid_transition = driver.post(
            "/driver/orders/1/status",
            data={
                "csrf_token": self.csrf_token(driver, "/driver/orders"),
                "status": "delivered",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Update the delivery status in order.", invalid_transition.data)
        driver.post(
            "/driver/orders/1/status",
            data={
                "csrf_token": self.csrf_token(driver, "/driver/orders"),
                "status": "out_for_delivery",
            },
        )
        self.assertIn(b"Out for delivery", shopper.get("/orders/1").data)
        delivered = driver.post(
            "/driver/orders/1/status",
            data={
                "csrf_token": self.csrf_token(driver, "/driver/orders"),
                "status": "delivered",
            },
            follow_redirects=True,
        )
        self.assertIn(b"You earned 2.00 virtual coins.", delivered.data)
        confirmation = shopper.get("/orders/1")
        self.assertIn(b"Delivery status:</strong> Delivered", confirmation.data)
        self.assertIn(b"Driver: Assigned Driver", confirmation.data)
        driver_dashboard = driver.get("/driver")
        self.assertIn(b"Completed deliveries", driver_dashboard.data)
        self.assertIn(b">1</span>", driver_dashboard.data)
        self.assertIn(b"Total coins received", driver_dashboard.data)
        self.assertIn(b"2.00 coins", driver_dashboard.data)
        self.assertIn(b"Reward earned", driver.get("/driver/orders").data)

        duplicate_delivery = driver.post(
            "/driver/orders/1/status",
            data={
                "csrf_token": self.csrf_token(driver, "/driver/orders"),
                "status": "delivered",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Update the delivery status in order.", duplicate_delivery.data)
        connection = sqlite3.connect(self.database)
        self.assertEqual(
            connection.execute(
                "SELECT driver_coin_balance FROM users WHERE id = ?", (driver_id,)
            ).fetchone(),
            (200,),
        )
        self.assertEqual(
            connection.execute(
                "SELECT driver_coin_reward FROM orders WHERE id = 1"
            ).fetchone(),
            (200,),
        )
        connection.close()

    def test_checkout_assigns_orders_round_robin_to_active_drivers(self):
        connection = sqlite3.connect(self.database)
        driver_ids = []
        for number in (1, 2):
            cursor = connection.execute(
                """INSERT INTO users (name, email, password_hash, role)
                   VALUES (?, ?, ?, 'driver')""",
                (
                    "Round Robin Driver %s" % number,
                    "round-robin-%s@example.com" % number,
                    generate_password_hash("driverpass2"),
                ),
            )
            driver_ids.append(cursor.lastrowid)
        shop_id = connection.execute(
            "INSERT INTO shops (name) VALUES ('Round Robin Shop')"
        ).lastrowid
        connection.execute(
            """INSERT INTO products (shop_id, name, category, price_cents)
               VALUES (?, 'Round Robin Product', 'Home', 1000)""",
            (shop_id,),
        )
        connection.commit()
        connection.close()

        shopper = self.app.test_client()
        self.create_account(shopper, "user", "round-robin-buyer@example.com")
        for _ in range(3):
            shopper.post(
                "/cart/add/1",
                data={
                    "csrf_token": self.csrf_token(shopper, "/products/1"),
                    "quantity": "1",
                },
            )
            shopper.post(
                "/cart/checkout",
                data={"csrf_token": self.csrf_token(shopper, "/cart")},
            )

        connection = sqlite3.connect(self.database)
        assignments = connection.execute(
            """SELECT assigned_driver_id, delivery_status
               FROM orders ORDER BY id"""
        ).fetchall()
        connection.close()
        self.assertEqual(
            assignments,
            [
                (driver_ids[0], "assigned"),
                (driver_ids[1], "assigned"),
                (driver_ids[0], "assigned"),
            ],
        )
        driver = self.app.test_client()
        driver.post(
            "/login",
            data={
                "csrf_token": self.csrf_token(driver, "/login"),
                "email": "round-robin-1@example.com",
                "password": "driverpass2",
            },
        )
        driver.post(
            "/driver/orders/1/status",
            data={
                "csrf_token": self.csrf_token(driver, "/driver/orders"),
                "status": "out_for_delivery",
            },
        )
        response = driver.post(
            "/driver/orders/1/cancel",
            data={"csrf_token": self.csrf_token(driver, "/driver/orders")},
            follow_redirects=True,
        )
        self.assertIn(b"Order cancelled and reassigned to another driver.", response.data)
        connection = sqlite3.connect(self.database)
        self.assertEqual(
            connection.execute(
                "SELECT assigned_driver_id, delivery_status FROM orders WHERE id = 1"
            ).fetchone(),
            (driver_ids[1], "assigned"),
        )
        connection.close()

        replacement_driver = self.app.test_client()
        replacement_driver.post(
            "/login",
            data={
                "csrf_token": self.csrf_token(replacement_driver, "/login"),
                "email": "round-robin-2@example.com",
                "password": "driverpass2",
            },
            follow_redirects=True,
        )
        self.assertIn(b"ORDER ML-000001", replacement_driver.get("/driver/orders").data)

    def test_admin_cannot_disable_demote_or_delete_own_account(self):
        self.create_admin()
        admin = self.app.test_client()
        admin.post(
            "/login",
            data={
                "csrf_token": self.csrf_token(admin, "/login"),
                "email": "admin@example.com",
                "password": "securepass1",
            },
        )
        connection = sqlite3.connect(self.database)
        admin_id = connection.execute(
            "SELECT id FROM users WHERE email = 'admin@example.com'"
        ).fetchone()[0]
        connection.close()

        for action in ("toggle", "delete"):
            response = admin.post(
                "/admin/users/%s/%s" % (admin_id, action),
                data={"csrf_token": self.csrf_token(admin, "/admin/users")},
                follow_redirects=True,
            )
            self.assertIn(b"own admin account", response.data)

        response = admin.post(
            "/admin/users/%s/edit" % admin_id,
            data={
                "csrf_token": self.csrf_token(admin, "/admin/users/%s/edit" % admin_id),
                "name": "Market Admin",
                "email": "admin@example.com",
                "role": "vendor",
                "new_password": "",
                "confirm_password": "",
            },
            follow_redirects=True,
        )
        self.assertIn(b"own admin role", response.data)
        connection = sqlite3.connect(self.database)
        self.assertEqual(
            connection.execute(
                "SELECT role, is_enabled FROM users WHERE id = ?", (admin_id,)
            ).fetchone(),
            ("admin", 1),
        )
        connection.close()

    def test_existing_shop_role_account_can_open_marketplace(self):
        shop_database = os.path.join(self.temp_dir.name, "shop-role.sqlite")
        connection = sqlite3.connect(shop_database)
        connection.execute(
            """CREATE TABLE users (
                   id INTEGER PRIMARY KEY AUTOINCREMENT,
                   name TEXT NOT NULL,
                   email TEXT NOT NULL UNIQUE,
                   password_hash TEXT NOT NULL,
                   role TEXT NOT NULL CHECK (role IN ('user', 'vendor', 'admin', 'shop'))
               )"""
        )
        connection.execute(
            "INSERT INTO users (name, email, password_hash, role) VALUES (?, ?, ?, ?)",
            ("Shop Account", "shop@example.com", generate_password_hash("securepass1"), "shop"),
        )
        connection.commit()
        connection.close()

        shop_app = create_app(
            {
                "TESTING": True,
                "SECRET_KEY": "test-key",
                "DATABASE": shop_database,
                "UPLOAD_FOLDER": os.path.join(self.temp_dir.name, "shop-uploads"),
            }
        )
        connection = sqlite3.connect(shop_database)
        self.assertEqual(
            connection.execute(
                "SELECT is_enabled FROM users WHERE email = 'shop@example.com'"
            ).fetchone(),
            (1,),
        )
        shop_id = connection.execute(
            "INSERT INTO shops (owner_id, name) VALUES (1, 'Owned Shop')"
        ).lastrowid
        connection.executemany(
            """INSERT INTO products
               (shop_id, name, category, price_cents) VALUES (?, ?, 'Home', 1000)""",
            [(shop_id, "Shop product %s" % number) for number in range(1, 7)],
        )
        other_owner_id = connection.execute(
            "INSERT INTO users (name, email, password_hash, role) VALUES (?, ?, ?, ?)",
            ("Other owner", "other@example.com", generate_password_hash("securepass1"), "vendor"),
        ).lastrowid
        other_shop_id = connection.execute(
            "INSERT INTO shops (owner_id, name) VALUES (?, 'Other Shop')",
            (other_owner_id,),
        ).lastrowid
        connection.execute(
            """INSERT INTO products
               (shop_id, name, category, price_cents) VALUES (?, 'Other owner product', 'Home', 1000)""",
            (other_shop_id,),
        )
        connection.commit()
        connection.close()

        shop = shop_app.test_client()
        response = shop.post(
            "/login",
            data={
                "csrf_token": self.csrf_token(shop, "/login"),
                "email": "shop@example.com",
                "password": "securepass1",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Independent shops", response.data)
        self.assertEqual(shop.get("/marketplace").status_code, 200)
        first_page = shop.get("/vendor")
        for number in range(2, 7):
            self.assertIn(("Shop product %s" % number).encode(), first_page.data)
        self.assertNotIn(b"Shop product 1", first_page.data)
        self.assertIn(b"shop_1_page=2", first_page.data)
        second_page = shop.get("/vendor?shop_1_page=2")
        self.assertIn(b"Shop product 1", second_page.data)
        self.assertNotIn(b"Shop product 6", second_page.data)
        self.assertEqual(second_page.data.count(b"<tr"), 2)
        pdf = shop.get("/products/export.pdf")
        self.assertEqual(pdf.status_code, 200)
        self.assertEqual(pdf.mimetype, "application/pdf")
        self.assertTrue(pdf.data.startswith(b"%PDF-"))
        self.assertIn(b"Shop product 1", pdf.data)
        self.assertNotIn(b"Other owner product", pdf.data)
        self.assertEqual(shop.get("/products/export.pdf?shop_id=2").status_code, 404)

    def test_admin_product_table_paginates_five_records(self):
        self.create_admin()
        connection = sqlite3.connect(self.database)
        shop_id = connection.execute(
            "INSERT INTO shops (name) VALUES ('Admin Shop')"
        ).lastrowid
        connection.executemany(
            """INSERT INTO products
               (shop_id, name, category, price_cents) VALUES (?, ?, 'Home', 1000)""",
            [(shop_id, "Admin product %s" % number) for number in range(1, 7)],
        )
        connection.commit()
        connection.close()

        admin = self.app.test_client()
        admin.post(
            "/login",
            data={
                "csrf_token": self.csrf_token(admin, "/login"),
                "email": "admin@example.com",
                "password": "securepass1",
            },
        )
        first_page = admin.get("/admin/products")
        self.assertIn(b'data-sortable-table', first_page.data)
        self.assertIn(b'data-sort-type="number"', first_page.data)
        self.assertIn(b'data-sort-value="1000"', first_page.data)
        for number in range(2, 7):
            self.assertIn(("Admin product %s" % number).encode(), first_page.data)
        self.assertNotIn(b"Admin product 1", first_page.data)
        self.assertEqual(first_page.data.count(b"<tr"), 6)
        self.assertIn(b"/admin/products?page=2", first_page.data)
        second_page = admin.get("/admin/products?page=2")
        self.assertIn(b"Admin product 1", second_page.data)
        self.assertNotIn(b"Admin product 6", second_page.data)
        self.assertEqual(second_page.data.count(b"<tr"), 2)
        pdf = admin.get("/products/export.pdf")
        self.assertEqual(pdf.status_code, 200)
        self.assertEqual(pdf.mimetype, "application/pdf")
        self.assertTrue(pdf.data.startswith(b"%PDF-"))
        self.assertIn(b"Admin product 1", pdf.data)
        self.assertIn(b"Admin product 6", pdf.data)

    def test_admin_shop_and_user_tables_paginate_five_records(self):
        self.create_admin()
        connection = sqlite3.connect(self.database)
        connection.executemany(
            "INSERT INTO shops (name) VALUES (?)",
            [("Admin Shop %s" % number,) for number in range(1, 7)],
        )
        connection.executemany(
            """INSERT INTO users (name, email, password_hash, role)
               VALUES (?, ?, ?, 'user')""",
            [
                (
                    "Admin User %s" % number,
                    "admin-user-%s@example.com" % number,
                    generate_password_hash("securepass1"),
                )
                for number in range(1, 7)
            ],
        )
        connection.commit()
        connection.close()

        admin = self.app.test_client()
        admin.post(
            "/login",
            data={
                "csrf_token": self.csrf_token(admin, "/login"),
                "email": "admin@example.com",
                "password": "securepass1",
            },
        )

        first_shop_page = admin.get("/admin/shops")
        for number in range(1, 6):
            self.assertIn(("Admin Shop %s" % number).encode(), first_shop_page.data)
        self.assertNotIn(b"Admin Shop 6", first_shop_page.data)
        self.assertEqual(first_shop_page.data.count(b"<tr"), 6)
        self.assertIn(b"/admin/shops?page=2", first_shop_page.data)
        second_shop_page = admin.get("/admin/shops?page=2")
        self.assertIn(b"Admin Shop 6", second_shop_page.data)
        self.assertNotIn(b"Admin Shop 5", second_shop_page.data)
        self.assertEqual(second_shop_page.data.count(b"<tr"), 2)

        first_user_page = admin.get("/admin/users")
        for number in range(2, 7):
            self.assertIn(("Admin User %s" % number).encode(), first_user_page.data)
        self.assertNotIn(b"Admin User 1", first_user_page.data)
        self.assertEqual(first_user_page.data.count(b"<tr"), 6)
        self.assertIn(b"/admin/users?page=2", first_user_page.data)
        second_user_page = admin.get("/admin/users?page=2")
        self.assertIn(b"Admin User 1", second_user_page.data)
        self.assertNotIn(b"Admin User 2", second_user_page.data)
        self.assertEqual(second_user_page.data.count(b"<tr"), 3)

    def test_admin_driver_table_paginates_five_records(self):
        self.create_admin()
        connection = sqlite3.connect(self.database)
        connection.executemany(
            """INSERT INTO users (name, email, password_hash, role)
               VALUES (?, ?, ?, 'driver')""",
            [
                (
                    "Admin Driver %s" % number,
                    "admin-driver-%s@example.com" % number,
                    generate_password_hash("securepass1"),
                )
                for number in range(1, 7)
            ],
        )
        connection.commit()
        connection.close()

        admin = self.app.test_client()
        admin.post(
            "/login",
            data={
                "csrf_token": self.csrf_token(admin, "/login"),
                "email": "admin@example.com",
                "password": "securepass1",
            },
        )
        first_page = admin.get("/admin/drivers")
        for number in range(2, 7):
            self.assertIn(("Admin Driver %s" % number).encode(), first_page.data)
        self.assertNotIn(b"Admin Driver 1", first_page.data)
        self.assertEqual(first_page.data.count(b"<tr"), 6)
        self.assertIn(b"/admin/drivers?page=2", first_page.data)

        second_page = admin.get("/admin/drivers?page=2")
        self.assertIn(b"Admin Driver 1", second_page.data)
        self.assertNotIn(b"Admin Driver 2", second_page.data)
        self.assertEqual(second_page.data.count(b"<tr"), 2)

    def test_vendor_can_manage_multiple_shops_and_delete_one(self):
        vendor = self.app.test_client()
        self.create_account(vendor, "vendor", "multi-shop@example.com")

        shop_ids = []
        for shop_name in ("First Shop", "Second Shop"):
            response = vendor.post(
                "/vendor/shop/new",
                data={
                    "csrf_token": self.csrf_token(vendor, "/vendor/shop/new"),
                    "name": shop_name,
                    "description": "",
                    "banner_url": "",
                },
                follow_redirects=True,
            )
            self.assertIn(shop_name.encode(), response.data)
            connection = sqlite3.connect(self.database)
            shop_ids.append(
                connection.execute(
                    "SELECT id FROM shops WHERE name = ?", (shop_name,)
                ).fetchone()[0]
            )
            connection.close()

        for shop_id, product_name in zip(shop_ids, ("First product", "Second product")):
            response = vendor.post(
                "/products/new",
                data={
                    "csrf_token": self.csrf_token(vendor, "/vendor"),
                    "shop_id": str(shop_id),
                    "name": product_name,
                    "description": "",
                    "category": "Home",
                    "price": "12.00",
                    "image_url": "",
                },
                follow_redirects=True,
            )
            self.assertIn(product_name.encode(), response.data)

        dashboard = vendor.get("/vendor")
        for shop_name in ("First Shop", "Second Shop"):
            self.assertIn(shop_name.encode(), dashboard.data)
        self.assertIn(b"First product", dashboard.data)
        self.assertIn(b"Second product", dashboard.data)

        response = vendor.post(
            "/shops/%s/delete" % shop_ids[0],
            data={"csrf_token": self.csrf_token(vendor, "/vendor")},
            follow_redirects=True,
        )
        self.assertNotIn(b"First Shop", response.data)
        self.assertNotIn(b"First product", response.data)
        self.assertIn(b"Second Shop", response.data)
        self.assertIn(b"Second product", response.data)
        connection = sqlite3.connect(self.database)
        remaining = connection.execute(
            """SELECT s.name, p.name FROM shops s
               JOIN products p ON p.shop_id = s.id"""
        ).fetchall()
        connection.close()
        self.assertEqual(remaining, [("Second Shop", "Second product")])

    def test_existing_single_shop_database_migrates_without_losing_products(self):
        legacy_database = os.path.join(self.temp_dir.name, "legacy-market.sqlite")
        connection = sqlite3.connect(legacy_database)
        connection.executescript(
            """
            CREATE TABLE users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK (role IN ('user', 'vendor', 'admin'))
            );
            CREATE TABLE shops (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_id INTEGER UNIQUE REFERENCES users(id) ON DELETE SET NULL,
                name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                banner_url TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE products (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                shop_id INTEGER NOT NULL REFERENCES shops(id) ON DELETE CASCADE,
                name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                category TEXT NOT NULL,
                price_cents INTEGER NOT NULL CHECK (price_cents > 0),
                image_url TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE cart_items (
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
                quantity INTEGER NOT NULL CHECK (quantity BETWEEN 1 AND 99),
                PRIMARY KEY (user_id, product_id)
            );
            CREATE TABLE orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                customer_name TEXT NOT NULL,
                customer_email TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                total_cents INTEGER NOT NULL CHECK (total_cents >= 0)
            );
            CREATE TABLE order_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
                product_name TEXT NOT NULL,
                shop_name TEXT NOT NULL,
                quantity INTEGER NOT NULL CHECK (quantity BETWEEN 1 AND 99),
                unit_price_cents INTEGER NOT NULL CHECK (unit_price_cents > 0)
            );
            """
        )
        connection.execute(
            "INSERT INTO users (name, email, password_hash, role) VALUES (?, ?, ?, ?)",
            ("Legacy Vendor", "legacy@example.com", generate_password_hash("securepass1"), "vendor"),
        )
        connection.execute(
            "INSERT INTO shops (owner_id, name) VALUES (1, 'Legacy Shop')"
        )
        connection.execute(
            """INSERT INTO products (shop_id, name, category, price_cents)
               VALUES (1, 'Legacy Product', 'Home', 1000)"""
        )
        connection.execute(
            "INSERT INTO cart_items (user_id, product_id, quantity) VALUES (1, 1, 2)"
        )
        connection.execute(
            """INSERT INTO orders
               (user_id, customer_name, customer_email, total_cents)
               VALUES (1, 'Legacy Vendor', 'legacy@example.com', 2000)"""
        )
        connection.execute(
            """INSERT INTO order_items
               (order_id, product_name, shop_name, quantity, unit_price_cents)
               VALUES (1, 'Legacy Product', 'Legacy Shop', 2, 1000)"""
        )
        connection.commit()
        connection.close()

        migrated_app = create_app(
            {
                "TESTING": True,
                "SECRET_KEY": "test-key",
                "DATABASE": legacy_database,
                "UPLOAD_FOLDER": os.path.join(self.temp_dir.name, "legacy-uploads"),
            }
        )
        connection = sqlite3.connect(legacy_database)
        connection.execute(
            "INSERT INTO users (name, email, password_hash, role) VALUES (?, ?, ?, ?)",
            ("Migrated Shop Owner", "migrated-shop@example.com",
             generate_password_hash("securepass1"), "shop"),
        )
        connection.commit()
        self.assertEqual(
            connection.execute(
                "SELECT role FROM users WHERE email = 'migrated-shop@example.com'"
            ).fetchone(),
            ("shop",),
        )
        connection.execute(
            "INSERT INTO users (name, email, password_hash, role) VALUES (?, ?, ?, ?)",
            ("Migrated Driver", "migrated-driver@example.com",
             generate_password_hash("securepass1"), "driver"),
        )
        self.assertEqual(
            connection.execute(
                "SELECT role FROM users WHERE email = 'migrated-driver@example.com'"
            ).fetchone(),
            ("driver",),
        )
        self.assertEqual(
            connection.execute(
                "SELECT is_available FROM products WHERE name = 'Legacy Product'"
            ).fetchone(),
            (1,),
        )
        self.assertEqual(
            connection.execute(
                "SELECT is_enabled FROM shops WHERE name = 'Legacy Shop'"
            ).fetchone(),
            (1,),
        )
        self.assertEqual(
            connection.execute(
                "SELECT delivery_status, assigned_driver_id FROM orders WHERE id = 1"
            ).fetchone(),
            ("pending", None),
        )
        self.assertEqual(
            connection.execute(
                "SELECT shop_id, shop_mobile_number FROM order_items WHERE id = 1"
            ).fetchone(),
            (None, ""),
        )
        self.assertEqual(
            connection.execute(
                """SELECT ci.quantity FROM cart_items ci
                   JOIN users u ON u.id = ci.user_id
                   JOIN products p ON p.id = ci.product_id
                   WHERE u.email = 'legacy@example.com' AND p.name = 'Legacy Product'"""
            ).fetchone(),
            (2,),
        )
        connection.close()
        vendor = migrated_app.test_client()
        response = vendor.post(
            "/login",
            data={
                "csrf_token": self.csrf_token(vendor, "/login"),
                "email": "legacy@example.com",
                "password": "securepass1",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Legacy Product", response.data)
        self.assertIn(b"Legacy Shop", response.data)

        response = vendor.post(
            "/vendor/shop/new",
            data={
                "csrf_token": self.csrf_token(vendor, "/vendor/shop/new"),
                "name": "New Shop",
                "description": "",
                "banner_url": "",
            },
            follow_redirects=True,
        )
        self.assertIn(b"New Shop", response.data)
        connection = sqlite3.connect(legacy_database)
        self.assertEqual(
            connection.execute("SELECT COUNT(*) FROM shops").fetchone()[0], 2
        )
        self.assertEqual(
            connection.execute("SELECT name FROM products").fetchone()[0],
            "Legacy Product",
        )
        self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
        connection.close()

    def test_admin_can_create_update_and_delete_shops_and_products(self):
        self.create_admin()
        admin = self.app.test_client()
        response = admin.post(
            "/login",
            data={
                "csrf_token": self.csrf_token(admin, "/login"),
                "email": "admin@example.com",
                "password": "securepass1",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Marketplace admin", response.data)
        self.assertIn(b"/static/admin-control.svg", response.data)
        admin_image = admin.get("/static/admin-control.svg")
        try:
            self.assertEqual(admin_image.status_code, 200)
            self.assertEqual(admin_image.mimetype, "image/svg+xml")
        finally:
            admin_image.close()
        self.assertIn(b">Admin</span>", response.data)
        self.assertIn(b'href="/admin/shops"', response.data)
        self.assertIn(b'href="/admin/users"', response.data)
        self.assertIn(b'href="/admin/products"', response.data)
        self.assertNotIn(b'href="/marketplace"', response.data)
        self.assertNotIn(b'href="/cart"', response.data)
        self.assertEqual(admin.get("/marketplace").status_code, 200)

        response = admin.post(
            "/admin/shops/new",
            data={
                "csrf_token": self.csrf_token(admin, "/admin/shops/new"),
                "name": "Admin Shop",
                "description": "Admin-created shop",
                "banner_url": "",
                "owner_id": "",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Admin Shop", response.data)

        response = admin.post(
            "/products/new",
            data={
                "csrf_token": self.csrf_token(admin, "/products/new"),
                "shop_id": "1",
                "name": "First product",
                "description": "",
                "category": "Art",
                "price": "10.00",
                "image_url": "",
            },
            follow_redirects=True,
        )
        self.assertIn(b"First product", response.data)

        response = admin.post(
            "/products/1/edit",
            data={
                "csrf_token": self.csrf_token(admin, "/products/1/edit"),
                "shop_id": "1",
                "name": "Updated product",
                "description": "Edited by admin",
                "category": "Art",
                "price": "12.75",
                "image_url": "",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Updated product", response.data)
        self.assertIn(b"$12.75", response.data)
        detail = admin.get("/products/1")
        self.assertIn(b"Updated product", detail.data)
        self.assertIn(b"Edited by admin", detail.data)
        response = admin.post(
            "/cart/add/1",
            data={
                "csrf_token": self.csrf_token(admin, "/products/1"),
                "quantity": "1",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Added to your cart.", response.data)
        self.assertIn(b"Updated product", admin.get("/cart").data)

        token = self.csrf_token(admin, "/admin/products")
        response = admin.post(
            "/products/1/delete",
            data={"csrf_token": token},
            follow_redirects=True,
        )
        self.assertNotIn(b"Updated product", response.data)
        response = admin.post(
            "/shops/1/delete",
            data={"csrf_token": self.csrf_token(admin, "/admin/shops")},
            follow_redirects=True,
        )
        self.assertNotIn(b"Admin Shop", response.data)

    def test_forms_reject_invalid_image_urls_and_prices(self):
        vendor = self.app.test_client()
        self.create_account(vendor, "vendor", "invalid@example.com")
        response = vendor.post(
            "/vendor/shop/new",
            data={
                "csrf_token": self.csrf_token(vendor, "/vendor/shop/new"),
                "name": "Invalid Shop",
                "mobile_number": "not a phone number",
                "description": "",
                "banner_url": "javascript:alert(1)",
            },
        )
        self.assertIn(b"Enter a valid banner URL", response.data)
        self.assertIn(b"Enter a valid mobile number with 7 to 15 digits.", response.data)

    def test_vendor_can_upload_and_replace_product_image(self):
        vendor = self.app.test_client()
        self.create_account(vendor, "vendor", "images@example.com")
        vendor.post(
            "/vendor/shop/new",
            data={
                "csrf_token": self.csrf_token(vendor, "/vendor/shop/new"),
                "name": "Image Shop",
                "description": "",
                "banner_url": "",
            },
        )

        response = vendor.post(
            "/products/new",
            data={
                "csrf_token": self.csrf_token(vendor, "/vendor"),
                "shop_id": "1",
                "name": "Picture Frame",
                "description": "",
                "category": "Home",
                "price": "24.00",
                "image_file": (io.BytesIO(b"\x89PNG\r\n\x1a\noriginal-image"), "frame.png"),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertIn(b"Picture Frame", response.data)
        first_image = re.search(rb'src="(/uploads/[^"]+)"', response.data).group(1).decode()
        first_response = vendor.get(first_image)
        try:
            self.assertEqual(first_response.status_code, 200)
        finally:
            first_response.close()

        response = vendor.post(
            "/products/1/edit",
            data={
                "csrf_token": self.csrf_token(vendor, "/products/1/edit"),
                "name": "Picture Frame",
                "description": "",
                "category": "Home",
                "price": "24.00",
                "image_file": (io.BytesIO(b"\xff\xd8\xffreplacement-image"), "replacement.jpg"),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        second_image = re.search(rb'src="(/uploads/[^"]+)"', response.data).group(1).decode()
        self.assertNotEqual(first_image, second_image)
        self.assertEqual(vendor.get(first_image).status_code, 404)
        second_response = vendor.get(second_image)
        try:
            self.assertEqual(second_response.data, b"\xff\xd8\xffreplacement-image")
        finally:
            second_response.close()

        response = vendor.post(
            "/products/1/edit",
            data={
                "csrf_token": self.csrf_token(vendor, "/products/1/edit"),
                "name": "Picture Frame",
                "description": "",
                "category": "Home",
                "price": "24.00",
                "image_file": (io.BytesIO(b"not an image"), "bad.png"),
            },
            content_type="multipart/form-data",
        )
        self.assertIn(b"Upload a valid JPG, PNG, GIF, or WEBP image", response.data)
        second_response = vendor.get(second_image)
        try:
            self.assertEqual(second_response.status_code, 200)
        finally:
            second_response.close()

    def test_vendor_can_upload_and_replace_shop_logo(self):
        vendor = self.app.test_client()
        self.create_account(vendor, "vendor", "logo@example.com")
        response = vendor.post(
            "/vendor/shop/new",
            data={
                "csrf_token": self.csrf_token(vendor, "/vendor/shop/new"),
                "name": "Logo Shop",
                "description": "A shop with a logo.",
                "banner_url": "",
                "logo_file": (io.BytesIO(b"\x89PNG\r\n\x1a\nshop-logo"), "logo.png"),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertIn(b"Logo Shop", response.data)
        first_logo = re.search(
            rb'<img class="shop-logo shop-logo-large" src="([^"]+)"', response.data
        ).group(1).decode()

        response = vendor.post(
            "/shops/1/edit",
            data={
                "csrf_token": self.csrf_token(vendor, "/shops/1/edit"),
                "name": "Logo Shop",
                "description": "Updated shop details.",
                "banner_url": "",
                "logo_url": "",
                "logo_file": (io.BytesIO(b"\xff\xd8\xffnew-shop-logo"), "new-logo.jpg"),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        second_logo = re.search(
            rb'<img class="shop-logo shop-logo-large" src="([^"]+)"', response.data
        ).group(1).decode()
        self.assertNotEqual(first_logo, second_logo)
        self.assertEqual(vendor.get(first_logo).status_code, 404)
        logo_response = vendor.get(second_logo)
        try:
            self.assertEqual(logo_response.data, b"\xff\xd8\xffnew-shop-logo")
        finally:
            logo_response.close()

        catalog = vendor.get("/marketplace")
        self.assertIn(second_logo.encode(), catalog.data)


if __name__ == "__main__":
    unittest.main()
