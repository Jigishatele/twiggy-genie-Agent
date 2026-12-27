import { useEffect, useState } from 'react';
import { type Order, api, label } from './api.ts';
import { Dialog } from './Forms.tsx';

export function OrdersDialog({ onClose }: { onClose: () => void }) {
  const [orders, setOrders] = useState<Order[] | null>(null);
  const [error, setError] = useState('');
  useEffect(() => { api('/orders').then((r) => setOrders(r.orders), (e) => setError(e.message)); }, []);
  return (
    <Dialog title="My orders" onClose={onClose}>
      {error && <p className="error" role="alert">{error}</p>}
      {orders?.length === 0 && <p className="hint">No orders yet. Your orders will show up here.</p>}
      {!!orders?.length && (
        <>
          <p className="hint">Your latest orders, up to 20.</p>
          <ul className="orders">
            {orders.map((order) => (
              <li key={order.order_id}>
                <p><strong>{order.restaurant.name}</strong><strong className="price">₹{order.total}</strong></p>
                <p>{order.items.map((item) => `${item.quantity} × ${item.name}`).join(', ')}</p>
                <small>{new Date(order.placed_at).toLocaleString('en-IN', { dateStyle: 'medium', timeStyle: 'short' })} · {label(order.status)}</small>
              </li>
            ))}
          </ul>
        </>
      )}
    </Dialog>
  );
}
