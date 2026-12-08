import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import { ClientMemories } from './ClientMemories';
import type { Memory } from '../../types';

const memo: Memory = {
  id: 5,
  scope: 'customer',
  entity_id: '12',
  tipo: 'customer_memo',
  titulo: 'customer_memo',
  contenido:
    'acta del cierre: cliente pidio recalcular el presupuesto de instalacion del termo.\nSegunda linea con el acuerdo alcanzado.',
  topic_key: 'customer_memo',
  pin: false,
  status: 'active',
  created_at: '2026-08-18T18:02:00-04:00',
  updated_at: '2026-08-18T18:02:00-04:00',
};

describe('ClientMemories', () => {
  it('features the memo without an invented conversation provenance label', () => {
    render(<ClientMemories memories={[memo]} compact />);

    expect(screen.getByText(/acta del cierre/)).toBeInTheDocument();
    // The memo can span several conversations, so naming one of them would be a guess. The eyebrow
    // names the source it does have: the memory type.
    expect(screen.queryByText(/CONVERSACIÓN/i)).not.toBeInTheDocument();
    expect(screen.getByText('MEMO DEL CLIENTE')).toBeInTheDocument();
    expect(document.querySelector('.client-memories__memo small')).toBeNull();
  });

  it('names the conversation in the eyebrow when the row can name it', () => {
    render(<ClientMemories memories={[memo]} compact sourceConversationId={4} />);

    expect(screen.getByText('CONVERSACIÓN #4')).toBeInTheDocument();
  });

  it('names the conversation the row was captured from', () => {
    // The panel serializer exposes `origin_thread_id`, so the eyebrow names the real source
    // instead of falling back to the memory type.
    render(<ClientMemories memories={[{ ...memo, origin_thread_id: '42' }]} compact />);

    expect(screen.getByText('CONVERSACIÓN #42')).toBeInTheDocument();
    expect(screen.queryByText('MEMO DEL CLIENTE')).not.toBeInTheDocument();
  });

  it('keeps the type eyebrow for a memory captured outside a conversation', () => {
    render(<ClientMemories memories={[{ ...memo, origin_thread_id: null }]} compact />);

    expect(screen.getByText('MEMO DEL CLIENTE')).toBeInTheDocument();
    expect(screen.queryByText(/CONVERSACIÓN/)).not.toBeInTheDocument();
  });

  it('renders emphasis instead of literal asterisks', () => {
    const marked = { ...memo, contenido: 'El cliente **prefiere** contacto por la tarde.' };
    render(<ClientMemories memories={[marked]} compact />);

    const memoText = document.querySelector('.client-memories__memo-text') as HTMLElement;
    expect(memoText.querySelector('strong')).toHaveTextContent('prefiere');
    expect(memoText.textContent).not.toContain('**');
  });

  it('renders the memo as prose instead of one bold block', () => {
    render(<ClientMemories memories={[memo]} compact />);

    const memoText = document.querySelector('.client-memories__memo-text') as HTMLElement;
    expect(document.querySelector('.client-memories__memo > strong')).toBeNull();
    expect(memoText.textContent).toContain('acta del cierre');
    expect(memoText.textContent).toContain('Segunda linea con el acuerdo alcanzado.');
  });

  // L14 — the affordance used to be a text arrow that rendered as an underscore-like glyph.
  it('draws the view-all arrow with the panel icon instead of a text glyph', () => {
    render(<ClientMemories memories={[memo]} compact onViewAll={() => {}} />);

    const action = screen.getByRole('button', { name: 'Ver todo' });
    expect(action.textContent).toBe('Ver todo');
    expect(action.textContent).not.toContain('→');
    const arrow = action.querySelector('svg.icon');
    expect(arrow).not.toBeNull();
    // Decorative: the accessible name stays the action's own text.
    expect(arrow?.getAttribute('aria-hidden')).toBe('true');
  });

  it('keeps the count, the view-all action and one state chip per row', () => {
    const second: Memory = { ...memo, id: 6, tipo: 'preference', topic_key: 'contacto', contenido: 'Prefiere la mañana.', pin: false };
    render(<ClientMemories memories={[memo, second]} compact onViewAll={() => {}} />);

    expect(screen.getByRole('heading', { name: 'Memoria del cliente' })).toBeInTheDocument();
    expect(screen.getByText('2')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Ver todo' })).toBeInTheDocument();
    const row = document.querySelector('.client-memories__memo') as HTMLElement;
    expect(row.querySelectorAll('.client-memories__memo-state .badge')).toHaveLength(1);
    expect(row.querySelectorAll('.client-memories__memo-source')).toHaveLength(1);
  });
});
