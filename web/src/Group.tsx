import { useCallback, useEffect, useState } from 'react';
import { type Options, api, label } from './api.ts';
import { VegMark } from './Cart.tsx';
import { AllergenPicker } from './Forms.tsx';

/** Page behind a shared link. Friends need no account; the server still applies the host's diet and allergies. */
export function GroupPage({ code, options }: { code: string; options: Options }) {
  const [group, setGroup] = useState<any>(null);
  const [status, setStatus] = useState('');
  const load = useCallback(() => api(`/group/${code}`).then(setGroup, (e) => { setGroup(null); setStatus(e.message); }), [code]);
  useEffect(() => {
    void load();
    const timer = setInterval(load, 4000);
    return () => clearInterval(timer);
  }, [load]);

  const add = async (dish: any) => {
    const form = new FormData(document.querySelector<HTMLFormElement>('#guest')!);
    if (!String(form.get('name')).trim()) return setStatus('Enter your name first, so everyone knows whose dish it is.');
    try {
      await api(`/group/${code}/items`, { dish_id: dish.id, name: form.get('name'), allergens: form.getAll('allergens') });
      setStatus(`Added ${dish.name}.`);
      await load();
    } catch (e) { setStatus((e as Error).message); }
  };

  return (
    <main className="group">
      <p className="wordmark">Twiggy</p>
      {group ? (
        <>
          <h1>{group.host}'s group order{group.restaurant && ` from ${group.restaurant.name}`}</h1>
          <form id="guest" className="card" onSubmit={(e) => e.preventDefault()}>
            <label>Your name<input name="name" maxLength={24} autoComplete="given-name" /></label>
            <AllergenPicker allergens={options.allergens} chosen={[]} />
          </form>
          <p role="status" className="status">{status}</p>
          <div className="split">
            <section>
              <h2>Menu</h2>
              <p className="hint">Only dishes that suit {group.host}'s diet and allergies are listed.</p>
              <ul className="menu">
                {group.menu.map((dish: any) => (
                  <li key={dish.id}><VegMark type={dish.veg_type} /><span className="dish">{dish.name}<small>Spice {dish.spice_level}/5{dish.allergens.length > 0 && `, contains ${dish.allergens.map(label).join(', ').toLowerCase()}`}</small></span><span className="price">₹{dish.price}</span><button className="quiet" onClick={() => void add(dish)} aria-label={`Add ${dish.name}`}>Add</button></li>
                ))}
              </ul>
            </section>
            <section className="ticket">
              <h2>Shared cart</h2>
              <ul>{group.items.map((item: any) => <li key={item.dish_id + item.added_by}><VegMark type={item.veg_type} /><span className="dish">{item.quantity} × {item.name}<small>{item.added_by || group.host}</small></span><span className="price">₹{item.line_total}</span></li>)}</ul>
              <dl><div className="total"><dt>Total</dt><dd>₹{group.total}</dd></div></dl>
              <p className="hint">{group.host} places the order when everyone is done.</p>
            </section>
          </div>
        </>
      ) : <h1>{status || 'Opening the group order…'}</h1>}
    </main>
  );
}
