# Market Lane marketplace

A Flask and SQLite marketplace with one shared login page and five account roles:

- **Shopper:** browse shops and their products.
- **Vendor:** create and manage multiple shops, add shop banners/logos and products, and manage each shop's listings.
- **Shop owner:** manage shops assigned to the account.
- **Driver:** admin-created delivery-team account.
- **Admin:** create, update, and delete any shop or product.
- Admin shop, user, and product tables can be sorted by each data column; product sorting applies to the current page.
- Admins can enable or disable shops; disabled shops and their products are hidden from the marketplace.
- Admins can create and manage driver accounts from the Drivers page.
- Checkout automatically assigns orders round-robin to active drivers. Admins
  and shop owners can also assign or reassign orders from the Deliveries page.
- Drivers can edit their own profile and manage assigned orders, updating status
  through "Out for delivery" and "Delivered". Drivers can cancel an active
  delivery, which is reassigned to another active driver when possible.
- Drivers earn virtual coins equal to 10% of an order total when they mark it
  delivered; completed-delivery counts and coins received are shown on Driver
  home, with balances and per-order rewards available on driver pages.
- Customers see the current delivery status and assigned driver on order
  confirmation.
- Shop listings open detail pages with the shop's information and products.
- Shop mobile numbers are included with the relevant shop's products on order invoices.
- The marketplace product list can be filtered live by product name, shop, category, or description.
- Shop owners and admins can set product availability; unavailable products are marked and cannot be added to carts.
- All signed-in roles can open a product detail page from product listings.
- All signed-in roles can add products to a personal cart, update quantities, and remove items.
- Customers can place orders from the cart and download a PDF invoice; demo checkout does not process payments.
- Shop-owner and admin product tables show at most five products per page and can be exported to PDF.

Public sign-up supports shoppers, vendors, and shop owners. Driver and admin
accounts must be created by an administrator and cannot be selected through
public sign-up.

## Run locally

From the `market` folder:

```powershell
python -m pip install -r requirements.txt
python app.py
```

Open <http://127.0.0.1:5001> and create a shopper or vendor account. The SQLite
database is created automatically at `instance\market.sqlite`.
Vendors can manage multiple shops from the vendor studio; each shop has its own
product list, and deleting a shop also deletes its products.

Create the first admin account:

```powershell
python -m flask --app app create-admin
```

The command prompts for the admin name, email, and password. Admins use the same
login page as shoppers and vendors.

For stable sessions between app restarts, set a private key before starting:

```powershell
$env:MARKET_SECRET_KEY = (python -c "import secrets; print(secrets.token_hex(32))")
python app.py
```

The development key is not suitable for deployment. This is a local learning
project; configure HTTPS, a persistent private key, and appropriate security
controls before exposing it publicly.

## Tests

From this folder, run:

```powershell
python -m unittest discover -s tests -v
```

Shop banners may use HTTP/HTTPS image URLs. Shop logos and product photos may use
an image URL or an uploaded JPG, PNG, GIF, or WEBP file up to 5 MB; uploaded images
are stored in `instance\uploads`.
