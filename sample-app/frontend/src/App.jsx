import React, { useEffect, useState } from "react";
import { Link, NavLink, Route, Routes, useParams } from "react-router-dom";

function ProductsPage() {
  const [products, setProducts] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  useEffect(() => {
    fetch("/api/products")
      .then((res) => {
        if (!res.ok) {
          throw new Error(`Failed to load products (${res.status})`);
        }
        return res.json();
      })
      .then((data) => {
        setProducts(data.products);
        setLoading(false);
      })
      .catch((err) => {
        console.error("Products fetch failed:", err);
        setError(err.message);
        setLoading(false);
      });
  }, []);

  if (loading) {
    return <p className="muted">Loading catalog...</p>;
  }
  if (error) {
    return (
      <div className="banner-error" data-testid="products-error">
        {error}
      </div>
    );
  }

  return (
    <section>
      <h1 className="page-title">Developer Gear Store</h1>
      <div className="product-grid" data-testid="product-list">
        {products.map((product) => (
          <article
            key={product.id}
            className="card"
            data-testid={`product-card-${product.id}`}
          >
            <span className="muted">{product.category}</span>
            <h3>{product.name}</h3>
            <p className="muted">{product.description}</p>
            <p className="price" data-testid={`product-price-${product.id}`}>
              ${product.price.toFixed(2)}
            </p>
            <Link
              to={`/product/${product.id}`}
              className="btn"
              data-testid={`view-product-${product.id}`}
            >
              View Details
            </Link>
          </article>
        ))}
      </div>
    </section>
  );
}

function ProductDetailPage() {
  const { id } = useParams();
  const [product, setProduct] = useState(null);
  const [statusMsg, setStatusMsg] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    fetch(`/api/products/${id}`)
      .then((res) => {
        if (!res.ok) {
          throw new Error(`Failed to load product #${id} (${res.status})`);
        }
        return res.json();
      })
      .then((data) => setProduct(data))
      .catch((err) => {
        console.error("Product detail fetch failed:", err);
        setError(err.message);
      });
  }, [id]);

  async function handleAddToCart() {
    const res = await fetch("/api/cart", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ product_id: Number(id), quantity: 1 }),
    });
    if (!res.ok) {
      const msg = `Could not add to cart (${res.status})`;
      console.error(msg);
      setError(msg);
      return;
    }
    setStatusMsg("Added to cart.");
  }

  if (error) {
    return (
      <div className="banner-error" data-testid="product-detail-error">
        {error}
      </div>
    );
  }
  if (!product) {
    return <p className="muted">Loading product...</p>;
  }

  return (
    <section className="card">
      <span className="muted">{product.category}</span>
      <h1 className="page-title" data-testid="product-detail-title">
        {product.name}
      </h1>
      <p>{product.description}</p>
      <p className="price" data-testid="product-detail-price">
        ${product.price.toFixed(2)}
      </p>
      <button
        type="button"
        className="btn"
        data-testid="add-to-cart-btn"
        onClick={handleAddToCart}
      >
        Add to Cart
      </button>
      {statusMsg && (
        <div className="banner-success" data-testid="cart-status">
          {statusMsg}
        </div>
      )}
    </section>
  );
}

function CheckoutPage() {
  const [checkout, setCheckout] = useState(null);
  const [customerName, setCustomerName] = useState("Ada Lovelace");
  const [shippingAddress, setShippingAddress] = useState("123 Analytical Engine Way");
  const [submitting, setSubmitting] = useState(false);
  const [confirmation, setConfirmation] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    fetch("/api/checkout")
      .then((res) => {
        if (!res.ok) {
          throw new Error(`Checkout fetch failed (${res.status})`);
        }
        return res.json();
      })
      .then((data) => setCheckout(data))
      .catch((err) => {
        console.error("Checkout load error:", err);
        setError(err.message);
      });
  }, []);

  async function handlePlaceOrder(event) {
    event.preventDefault();
    setSubmitting(true);
    setError(null);
    try {
      const res = await fetch("/api/orders", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          customer_name: customerName,
          shipping_address: shippingAddress,
        }),
      });
      if (!res.ok) {
        throw new Error(`Order submission failed (${res.status})`);
      }
      const data = await res.json();
      if (!data.order_id) {
        throw new Error("Order response missing required field: order_id");
      }
      setConfirmation(`Order #${data.order_id} confirmed ($${data.total_amount.toFixed(2)})`);
    } catch (err) {
      console.error("Order submit error:", err);
      setError(err.message);
    } finally {
      setSubmitting(false);
    }
  }

  if (error && !checkout) {
    return (
      <div className="banner-error" data-testid="checkout-error">
        {error}
      </div>
    );
  }
  if (!checkout) {
    return <p className="muted">Loading checkout summary...</p>;
  }

  return (
    <section>
      <h1 className="page-title">Checkout</h1>
      <div className="checkout-layout">
        <div className="card" data-testid="checkout-summary">
          <h3>Order Summary ({checkout.item_count} items)</h3>
          {checkout.items.map((item) => (
            <div className="summary-row" key={item.cart_item_id}>
              <span>
                {item.name} x {item.quantity}
              </span>
              <span>${item.line_total.toFixed(2)}</span>
            </div>
          ))}
          <div className="summary-row">
            <span className="muted">Subtotal</span>
            <span data-testid="checkout-subtotal">${checkout.subtotal.toFixed(2)}</span>
          </div>
          <div className="summary-row">
            <span className="muted">Tax</span>
            <span data-testid="checkout-tax">${checkout.tax.toFixed(2)}</span>
          </div>
          <div className="summary-total">
            <span>Total</span>
            <span data-testid="checkout-total">${checkout.total_price.toFixed(2)}</span>
          </div>
        </div>

        <form className="card" onSubmit={handlePlaceOrder}>
          <h3>Shipping Details</h3>
          <div className="form-field">
            <label htmlFor="customer-name">Customer Name</label>
            <input
              id="customer-name"
              data-testid="customer-name-input"
              value={customerName}
              onChange={(e) => setCustomerName(e.target.value)}
              required
            />
          </div>
          <div className="form-field">
            <label htmlFor="shipping-address">Shipping Address</label>
            <input
              id="shipping-address"
              data-testid="shipping-address-input"
              value={shippingAddress}
              onChange={(e) => setShippingAddress(e.target.value)}
              required
            />
          </div>
          <button
            type="submit"
            className="btn"
            data-testid="place-order-btn"
            disabled={submitting}
          >
            {submitting ? "Placing Order..." : "Place Order"}
          </button>

          {confirmation && (
            <div className="banner-success" data-testid="order-confirmation">
              {confirmation}
            </div>
          )}
          {error && (
            <div className="banner-error" data-testid="checkout-submit-error">
              {error}
            </div>
          )}
        </form>
      </div>
    </section>
  );
}

function OrdersPage() {
  const [orders, setOrders] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  useEffect(() => {
    fetch("/api/orders")
      .then((res) => {
        if (!res.ok) {
          throw new Error(`Orders fetch failed (${res.status})`);
        }
        return res.json();
      })
      .then((data) => {
        setOrders(data.orders);
        setLoading(false);
      })
      .catch((err) => {
        console.error("Orders load error:", err);
        setError(err.message);
        setLoading(false);
      });
  }, []);

  if (loading) {
    return <p className="muted">Loading order history...</p>;
  }
  if (error) {
    return (
      <div className="banner-error" data-testid="orders-error">
        {error}
      </div>
    );
  }

  return (
    <section>
      <h1 className="page-title">Order History</h1>
      <div className="card" data-testid="orders-list">
        <table className="orders-table">
          <thead>
            <tr>
              <th>Order</th>
              <th>Customer</th>
              <th>Status</th>
              <th>Total</th>
            </tr>
          </thead>
          <tbody>
            {orders.map((order) => (
              <tr key={order.id} data-testid={`order-row-${order.id}`}>
                <td>#{order.id}</td>
                <td>{order.customer_name}</td>
                <td>{order.status}</td>
                <td>${order.total_amount.toFixed(2)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

export default function App() {
  return (
    <div className="app-shell">
      <header className="navbar">
        <Link to="/" className="brand">
          BlastRadius Store
        </Link>
        <nav className="nav-links">
          <NavLink to="/" end data-testid="nav-products">
            Products
          </NavLink>
          <NavLink to="/checkout" data-testid="nav-checkout">
            Checkout
          </NavLink>
          <NavLink to="/orders" data-testid="nav-orders">
            Orders
          </NavLink>
        </nav>
      </header>

      <main>
        <Routes>
          <Route path="/" element={<ProductsPage />} />
          <Route path="/product/:id" element={<ProductDetailPage />} />
          <Route path="/checkout" element={<CheckoutPage />} />
          <Route path="/orders" element={<OrdersPage />} />
        </Routes>
      </main>
    </div>
  );
}
