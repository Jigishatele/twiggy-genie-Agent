import { useState } from 'react';
import { type Cart, type Order, api, label } from './api.ts';

const STAGES = ['PLACED', 'ACCEPTED', 'PREPARING', 'OUT_FOR_DELIVERY', 'DELIVERED'];

/** The square-and-dot mark printed on every food packet in India. */
export function VegMark({ type }: { type: string }) {
  return <span className={`mark ${type}`} role="img" aria-label={type === 'veg' ? 'Vegetarian' : type === 'egg' ? 'Contains egg' : 'Non-vegetarian'} />;
}

export function CartPanel({ cart, order, onError }: { cart: Cart | null; order: Order | null; onError: (message: string) => void }) {
  const [copied, setCopied] = useState(''); // share code whose link is on the clipboard
  const change = (dishId: string, quantity: number) => api(`/cart/items/${dishId}`, { quantity }, 'PUT').catch((e) => onError(e.message));
  const share = async () => {
    try {
      const { code } = await api('/cart/share', {});
      await navigator.clipboard.writeText(`${location.origin}/g/${code}`).then(() => setCopied(code), () => {});
    } catch (e) { onError((e as Error).message); }
  };
  const perDish = new Map<string, number>();
  cart?.items.forEach((item) => perDish.set(item.dish_id, (perDish.get(item.dish_id) ?? 0) + item.quantity));

  return (
    <aside className="side" aria-label="Cart and order">
      {order && order.status !== 'CANCELLED' && (
        <section className="tracker" aria-live="polite">
          <h2>Order from {order.restaurant.name}</h2>
          <ol>{STAGES.map((stage, i) => <li key={stage} className={i <= STAGES.indexOf(order.status) ? 'reached' : ''} aria-current={stage === order.status ? 'step' : undefined}>{label(stage)}</li>)}</ol>
          {order.can_cancel && <button className="quiet" onClick={() => api(`/orders/${order.order_id}/cancel`, {}).catch((e) => onError(e.message))}>Cancel order</button>}
        </section>
      )}
      <section className="ticket">
        <h2>Your cart</h2>
        {cart?.restaurant ? (
          <>
            <p className="from">{cart.restaurant.name}</p>
            <ul>
              {cart.items.map((item) => (
                <li key={item.dish_id + item.added_by}>
                  <VegMark type={item.veg_type} />
                  <span className="dish">{item.name}{item.added_by && <small>added by {item.added_by}</small>}</span>
                  <span className="stepper">
                    <button aria-label={`One less ${item.name}`} onClick={() => change(item.dish_id, perDish.get(item.dish_id)! - 1)}>−</button>
                    <span>{item.quantity}</span>
                    <button aria-label={`One more ${item.name}`} onClick={() => change(item.dish_id, perDish.get(item.dish_id)! + 1)}>+</button>
                  </span>
                  <span className="price">₹{item.line_total}</span>
                </li>
              ))}
            </ul>
            <dl>
              <div><dt>Arrives in</dt><dd>{cart.eta_minutes} min</dd></div>
              <div className="total"><dt>Total</dt><dd>₹{cart.total}</dd></div>
            </dl>
            {cart.over_budget && <p className="warn">₹{cart.total - cart.budget!} over your ₹{cart.budget} budget</p>}
            {cart.share_code
              ? <p className="link">Friends can add dishes at <a href={`/g/${cart.share_code}`} target="_blank" rel="noreferrer">{copied === cart.share_code ? 'this link (copied)' : 'your group link'}</a></p>
              : <button className="quiet" onClick={share}>Order with friends</button>}
          </>
        ) : <p className="empty">Nothing here yet. Tell Genie what you'd like and it will show up on this ticket.</p>}
      </section>
    </aside>
  );
}
