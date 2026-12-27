export interface User { id: string; email: string | null; name: string; city: string; address: string; diet: string; allergens: string[]; budget: number | null }
export interface CartItem { dish_id: string; name: string; quantity: number; unit_price: number; line_total: number; veg_type: string; spice_level: number; added_by: string }
export interface Cart { restaurant: { id: string; name: string } | null; items: CartItem[]; total: number; eta_minutes: number | null; budget: number | null; over_budget: boolean; share_code: string | null }
export interface Preview { confirmation_id: string; restaurant: { name: string }; items: CartItem[]; total: number; address: string; eta_minutes: number; warnings: string[] }
export interface Order { order_id: string; status: string; restaurant: { name: string }; total: number; eta_minutes: number; placed_at: string; can_cancel: boolean; items: { name: string; quantity: number }[] }
export interface Trace { name: string; args: Record<string, unknown>; ok?: boolean; summary?: string; ms?: number }
export interface Message { role: 'user' | 'assistant' | 'update'; text: string; tools?: Trace[]; preview?: Preview; notice?: string }
export interface Options { cities: string[]; diets: string[]; allergens: string[]; model: string }

export async function api<T = any>(path: string, body?: unknown, method = body === undefined ? 'GET' : 'POST'): Promise<T> {
  const res = await fetch(`/api${path}`, { method, headers: { 'Content-Type': 'application/json' }, body: body === undefined ? undefined : JSON.stringify(body) });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error?.message ?? 'Could not reach Twiggy. Check your connection and try again.');
  return data;
}

/** Reads Genie's reply as it is produced. */
export async function streamChat(message: string, onEvent: (event: any) => void) {
  const res = await fetch('/api/chat', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ message }) });
  if (!res.ok || !res.body) throw new Error((await res.json().catch(() => null))?.error?.message ?? 'Genie is not reachable. Try again.');
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = '';
  for (;;) {
    const { done, value } = await reader.read();
    if (done) return;
    buffer += value;
    const parts = buffer.split('\n\n');
    buffer = parts.pop()!;
    for (const part of parts) if (part.startsWith('data: ')) onEvent(JSON.parse(part.slice(6)));
  }
}

export const label = (text: string) => text.replaceAll('_', ' ').toLowerCase().replace(/^\w/, (c) => c.toUpperCase());
export const DIET_LABEL: Record<string, string> = { veg: 'Vegetarian', jain: 'Jain', eggetarian: 'Eggetarian', nonveg: 'Non-vegetarian' };
