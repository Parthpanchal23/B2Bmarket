document.querySelectorAll("form[data-confirm]").forEach((form) => {
  form.addEventListener("submit", (event) => {
    if (!window.confirm(form.dataset.confirm)) {
      event.preventDefault();
    }
  });
});

document.querySelectorAll("table[data-sortable-table]").forEach((table) => {
  const headers = Array.from(table.querySelectorAll("thead th[data-sort-type]"));
  const body = table.tBodies[0];
  if (!body) {
    return;
  }

  headers.forEach((header) => {
    const button = header.querySelector(".table-sort-button");
    if (!button) {
      return;
    }

    button.addEventListener("click", () => {
      const direction = header.getAttribute("aria-sort") === "ascending" ? "descending" : "ascending";
      const columnIndex = header.cellIndex;
      const sortType = header.dataset.sortType;

      headers.forEach((item) => {
        item.setAttribute("aria-sort", "none");
        const indicator = item.querySelector(".table-sort-button span");
        if (indicator) {
          indicator.textContent = "↕";
        }
      });
      header.setAttribute("aria-sort", direction);
      button.querySelector("span").textContent = direction === "ascending" ? "↑" : "↓";

      const rows = Array.from(body.rows).map((row, index) => ({ row, index }));
      rows.sort((left, right) => {
        const leftCell = left.row.cells[columnIndex];
        const rightCell = right.row.cells[columnIndex];
        const leftValue = leftCell.dataset.sortValue || leftCell.textContent.trim();
        const rightValue = rightCell.dataset.sortValue || rightCell.textContent.trim();
        let comparison;

        if (sortType === "number") {
          comparison = Number(leftValue) - Number(rightValue);
        } else {
          comparison = leftValue.localeCompare(rightValue, undefined, {
            numeric: true,
            sensitivity: "base",
          });
        }

        return comparison === 0
          ? left.index - right.index
          : direction === "ascending" ? comparison : -comparison;
      });
      rows.forEach(({ row }) => body.appendChild(row));
    });
  });
});

const productSearchInput = document.querySelector("[data-product-search-input]");
if (productSearchInput) {
  const productCards = Array.from(document.querySelectorAll("[data-product-card]"));
  const productCount = document.querySelector("[data-product-count]");
  const noMatchingProducts = document.querySelector("[data-product-search-empty]");

  productSearchInput.addEventListener("input", () => {
    const query = productSearchInput.value.trim().toLocaleLowerCase();
    let visibleCount = 0;

    productCards.forEach((card) => {
      const matches = card.dataset.productSearch.toLocaleLowerCase().includes(query);
      card.hidden = !matches;
      if (matches) {
        visibleCount += 1;
      }
    });

    if (productCount) {
      productCount.textContent = `${visibleCount} ${visibleCount === 1 ? "product" : "products"}`;
    }
    if (noMatchingProducts) {
      noMatchingProducts.hidden = visibleCount > 0;
    }
  });
}

const quantityInput = document.querySelector("[data-quantity-input]");
const totalPrice = document.querySelector("[data-total-price]");

if (quantityInput && totalPrice) {
  const unitPriceCents = Number(totalPrice.dataset.unitPriceCents);
  const currencyFormatter = new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
  });
  const updateTotalPrice = () => {
    const quantity = quantityInput.valueAsNumber;
    if (!Number.isInteger(quantity) || quantity < 1 || quantity > 99) {
      totalPrice.textContent = "Choose 1-99";
      return;
    }
    totalPrice.textContent = currencyFormatter.format(unitPriceCents * quantity / 100);
  };

  quantityInput.addEventListener("input", updateTotalPrice);
  quantityInput.addEventListener("change", updateTotalPrice);
  updateTotalPrice();
}
