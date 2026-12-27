import '@fontsource-variable/bricolage-grotesque';
import '@fontsource-variable/instrument-sans';
import './style.css';
import { StrictMode, useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { type Cart, type Message, type Options, type Order, type User, DIET_LABEL, api, label } from './api.ts';
import { CartPanel } from './Cart.tsx';
import { Chat } from './Chat.tsx';
import { AuthPage, ConnectDialog, ProfileDialog } from './Forms.tsx';
import { GroupPage } from './Group.tsx';
import { OrdersDialog } from './Orders.tsx';
import { ThemeButton, applySavedTheme } from './theme.tsx';

const UPDATE_TEXT: Record<string, string> = {
  ACCEPTED: 'accepted your order', PREPARING: 'is cooking your food', OUT_FOR_DELIVERY: 'has sent your food out for delivery',
  DELIVERED: 'delivered your order. Enjoy!', CANCELLED: 'cancelled your order',
};

function Home({ user, options, setUser }: { user: User; options: Options; setUser: (user: User | null) => void }) {
  const [messages, setMessages] = useState<Message[]>([]);
  const [cart, setCart] = useState<Cart | null>(null);
  const [order, setOrder] = useState<Order | null>(null);
  const [dialog, setDialog] = useState<'profile' | 'connect' | 'orders' | null>(null);
  const [error, setError] = useState('');

  useEffect(() => {
    void api('/chat').then((chat) => setMessages(chat.messages)).catch((e) => setError(e.message));
    void api('/orders').then(({ orders }) => { if (orders[0] && !['DELIVERED', 'CANCELLED'].includes(orders[0].status)) setOrder(orders[0]); }).catch(() => {});
    const events = new EventSource('/api/events');
    events.onmessage = ({ data }) => {
      const event = JSON.parse(data);
      if (event.type === 'cart') setCart(event.data);
      if (event.type === 'order') {
        setOrder(event.data);
        setMessages((before) => [...before, { role: 'update', text: `${event.data.restaurant.name} ${UPDATE_TEXT[event.data.status]}` }]);
      }
    };
    return () => events.close();
  }, []);

  // The tracker appears as soon as an order is placed, before the first simulator step.
  const cartCount = cart?.items.length ?? 0;
  useEffect(() => { if (cart && !cartCount) void api('/orders').then(({ orders }) => { if (orders[0] && !['DELIVERED', 'CANCELLED'].includes(orders[0].status)) setOrder(orders[0]); }).catch(() => {}); }, [cartCount]);

  return (
    <div className="app">
      <header className="top">
        <p className="wordmark">Twiggy <span>Genie</span></p>
        <button className="guard" onClick={() => setDialog('profile')} title="Edit your profile">
          <b>{DIET_LABEL[user.diet]}</b>
          {user.allergens.map((allergen) => <span key={allergen}>No {label(allergen).toLowerCase()}</span>)}
          {user.budget && <span>₹{user.budget} budget</span>}
          <span>{user.city}</span>
        </button>
        <nav>
          <ThemeButton />
          <button className="quiet" onClick={() => setDialog('connect')}>Connect<span className="wide"> Claude</span></button>
          <button className="quiet" onClick={() => setDialog('orders')}>My orders</button>
          <button className="quiet" onClick={() => void api('/chat', undefined, 'DELETE').then(() => setMessages([]), (e) => setError(e.message))}>New chat</button>
          <button className="quiet" onClick={() => void api('/auth/logout', {}).then(() => setUser(null), (e) => setError(e.message))}>Log out</button>
        </nav>
      </header>
      {error && <p className="error banner" role="alert">{error} <button className="quiet" onClick={() => setError('')}>Dismiss</button></p>}
      <Chat messages={messages} setMessages={setMessages} />
      <CartPanel cart={cart} order={order} onError={setError} />
      {dialog === 'profile' && <ProfileDialog options={options} user={user} onUser={setUser} onClose={() => setDialog(null)} />}
      {dialog === 'orders' && <OrdersDialog onClose={() => setDialog(null)} />}
      {dialog === 'connect' && <ConnectDialog onClose={() => setDialog(null)} />}
    </div>
  );
}

function App() {
  const [options, setOptions] = useState<Options | null>(null);
  const [user, setUser] = useState<User | null | undefined>(undefined);
  const [error, setError] = useState('');
  useEffect(() => {
    api('/options').then(setOptions, (e) => setError(e.message));
    api('/me').then((r) => setUser(r.user), () => setUser(null));
  }, []);

  const groupCode = location.pathname.match(/^\/g\/([\w-]+)$/)?.[1];
  if (error) return <main className="group"><h1>{error}</h1></main>;
  if (!options || user === undefined) return null;
  if (groupCode) return <GroupPage code={groupCode} options={options} />;
  if (!user) return <AuthPage options={options} onUser={setUser} />;
  return <Home key={user.id} user={user} options={options} setUser={setUser} />;
}

applySavedTheme();
createRoot(document.getElementById('root')!).render(<StrictMode><App /></StrictMode>);
