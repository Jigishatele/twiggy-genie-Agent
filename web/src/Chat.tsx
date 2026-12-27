import { type FormEvent, useEffect, useRef, useState } from 'react';
import { type Message, type Preview, type Trace, streamChat } from './api.ts';
import { VegMark } from './Cart.tsx';
import { canListen, speak, useListening } from './voice.ts';

const STARTERS = [
  'Order something spicy under ₹300 that arrives in 30 minutes',
  'What should I eat right now?',
  'Mujhe kuch teekha chahiye 250 ke andar',
  'My usual, please',
];

const STEP: Record<string, string> = {
  view_cart: 'Checked your cart', search_restaurants: 'Searched restaurants', get_menu: 'Read the menu', add_to_cart: 'Added to cart',
  update_cart: 'Changed the cart', preview_order: 'Prepared a preview', place_order: 'Placed the order', track_order: 'Checked the order',
  cancel_order: 'Cancelled the order', get_usual: 'Looked up your favourites', get_suggestions: 'Checked the time and weather',
};

function ToolTrace({ tools, live }: { tools: Trace[]; live: boolean }) {
  if (!tools.length) return null;
  const ms = tools.reduce((sum, tool) => sum + (tool.ms ?? 0), 0);
  return (
    <details className="trace" open={live || undefined}>
      <summary>{live ? 'Working…' : `${tools.length} step${tools.length > 1 ? 's' : ''}, ${(ms / 1000).toFixed(1)} s`}</summary>
      <ol>
        {tools.map((tool, i) => (
          <li key={i} className={tool.ok === undefined ? 'running' : tool.ok ? 'ok' : 'refused'}>
            <strong>{tool.ok === false ? 'Refused' : STEP[tool.name] ?? tool.name}</strong> {tool.summary}
            <code>{tool.name}({Object.entries(tool.args).map(([key, value]) => `${key}: ${JSON.stringify(value)}`).join(', ')})</code>
          </li>
        ))}
      </ol>
    </details>
  );
}

function PreviewCard({ preview, active, onAnswer }: { preview: Preview; active: boolean; onAnswer: (text: string) => void }) {
  return (
    <section className="preview" aria-label="Order preview">
      <h3>{preview.restaurant.name}</h3>
      <ul>{preview.items.map((item) => <li key={item.dish_id + item.added_by}><VegMark type={item.veg_type} /><span>{item.quantity} × {item.name}<small>Spice {item.spice_level}/5</small></span><span className="price">₹{item.line_total}</span></li>)}</ul>
      <p className="sum"><span>{preview.eta_minutes} min to {preview.address}</span><strong>₹{preview.total}</strong></p>
      {preview.warnings.map((warning) => <p key={warning} className="warn">{warning}</p>)}
      {active && <div className="actions"><button className="primary" onClick={() => onAnswer('yes')}>Yes, place it</button><button className="quiet" onClick={() => onAnswer('no')}>Not yet</button></div>}
    </section>
  );
}

export function Chat({ messages, setMessages }: { messages: Message[]; setMessages: (update: (before: Message[]) => Message[]) => void }) {
  const [busy, setBusy] = useState(false);
  const [draft, setDraft] = useState('');
  const [voiceReplies, setVoiceReplies] = useState(false);
  const end = useRef<HTMLDivElement>(null);
  useEffect(() => { end.current?.scrollIntoView({ block: 'end' }); }, [messages]);

  const send = async (text: string, spoken = false) => {
    if (busy || !text.trim()) return;
    setBusy(true);
    setDraft('');
    // Order updates can arrive mid-reply, so the reply is found by identity, not by position.
    let reply: Message = { role: 'assistant', text: '', tools: [] };
    setMessages((before) => [...before, { role: 'user', text }, reply]);
    const update = (change: Partial<Message>) => {
      const previous = reply;
      const next = { ...previous, ...change };
      reply = next;
      setMessages((before) => before.map((message) => (message === previous ? next : message)));
    };
    try {
      await streamChat(text, (event) => {
        if (event.type === 'token') update({ text: reply.text + event.text });
        if (event.type === 'replace') update({ text: event.text });
        if (event.type === 'tool_start') update({ tools: [...reply.tools!, { name: event.name, args: event.args }] });
        if (event.type === 'tool_end') update({ tools: [...reply.tools!.slice(0, -1), event.trace] });
        if (event.type === 'preview') update({ preview: event.preview });
        if (event.type === 'notice') update({ notice: event.text });
        if (event.type === 'error') update({ text: event.message });
      });
    } catch (error) {
      update({ text: (error as Error).message });
    }
    setBusy(false);
    if (spoken || voiceReplies) speak(reply.text);
  };
  const { heard, problem, toggle } = useListening((text) => void send(text, true));
  const submit = (event: FormEvent) => { event.preventDefault(); void send(draft); };

  const lastReply = messages.findLast((message) => message.role === 'assistant');
  return (
    <main className="chat">
      <div className="log" role="log" aria-live="polite" aria-busy={busy}>
        {!messages.length && (
          <div className="welcome">
            <h1>What are you hungry for?</h1>
            <p>Name a dish, a budget or a mood, in English or Hinglish.</p>
            <div className="starters">{STARTERS.map((text) => <button key={text} onClick={() => void send(text)}>{text}</button>)}</div>
          </div>
        )}
        {messages.map((message, i) => message.role === 'assistant' ? (
          <article key={i} className="genie">
            <ToolTrace tools={message.tools ?? []} live={busy && message === lastReply} />
            {message.notice && <p className="notice">{message.notice}</p>}
            {message.text && <p>{message.text}</p>}
            {message.preview && <PreviewCard preview={message.preview} active={!busy && message === lastReply} onAnswer={(text) => void send(text)} />}
          </article>
        ) : <p key={i} className={message.role === 'user' ? 'user' : 'update'}>{message.text}</p>)}
        <div ref={end} />
      </div>
      <form className="composer" onSubmit={submit}>
        {problem && <p className="error" role="alert">{problem}</p>}
        <div className="bar">
          <input aria-label="Message Genie" placeholder={heard === null ? 'Message Genie' : 'Listening…'} value={heard ?? draft} readOnly={heard !== null} maxLength={1000} onChange={(e) => setDraft(e.target.value)} />
          {canListen && <button type="button" className={`icon ${heard !== null ? 'live' : ''}`} onClick={toggle} disabled={busy} aria-pressed={heard !== null} aria-label={heard === null ? 'Order by voice' : 'Stop listening'}>
            <svg viewBox="0 0 24 24" aria-hidden="true"><rect x="9" y="3" width="6" height="11" rx="3" /><path d="M5 11a7 7 0 0 0 14 0M12 18v3" /></svg>
          </button>}
          <button type="button" className={`icon ${voiceReplies ? 'on' : ''}`} onClick={() => { if (voiceReplies) speechSynthesis.cancel(); setVoiceReplies(!voiceReplies); }} aria-pressed={voiceReplies} aria-label="Read replies aloud">
            <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 9v6h4l5 4V5L8 9H4Z" /><path d="M16.5 8.5a5 5 0 0 1 0 7M19 6a8.5 8.5 0 0 1 0 12" /></svg>
          </button>
          <button className="primary" disabled={busy || !draft.trim()}>Send</button>
        </div>
      </form>
    </main>
  );
}
