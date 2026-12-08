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

  // Audit finding: the memo stores the case summary verbatim, so a memo written before F2a still
  // carries `Cliente: <name> (telefono <phone>)` and re-prints the identity the ficha already owns.
  it('drops the identity a legacy memo still carries and keeps its operational text', () => {
    const legacy: Memory = {
      ...memo,
      contenido:
        'Cliente: Marcela Fuentes (telefono +56 9 1111 1111)\nConversacion 41, turno 1\nIntencion: revisar el calefon\nClasificacion del caso: gasfiteria\nDatos capturados: comuna Nunoa',
    };
    render(<ClientMemories memories={[legacy]} compact />);

    expect(screen.queryByText(/Marcela Fuentes/)).not.toBeInTheDocument();
    expect(screen.queryByText(/1111 1111/)).not.toBeInTheDocument();
    // The operational content stays: the motive, the classification and what was captured.
    expect(screen.getByText(/revisar el calefon/)).toBeInTheDocument();
    expect(screen.getByText(/gasfiteria/)).toBeInTheDocument();
    expect(screen.getByText(/comuna Nunoa/)).toBeInTheDocument();
    // The prompt's own `Conversacion <id>, turno <n>` line is not operator prose either.
    expect(screen.queryByText(/Conversacion 41/)).not.toBeInTheDocument();
  });

  // A filter that dropped every `Cliente:` clause would eat operational notes like this one.
  it('keeps an operational clause that opens with Cliente: and carries no identity', () => {
    const note: Memory = { ...memo, id: 7, tipo: 'preference', topic_key: 'contacto', contenido: 'Cliente: prefiere contacto por la tarde.' };
    render(<ClientMemories memories={[note]} compact />);

    expect(screen.getByText(/prefiere contacto por la tarde/)).toBeInTheDocument();
  });

  // Audit follow-up: a long operational number is not identity evidence; the amount in this note
  // used to take the whole clause down with it.
  it('keeps an operational clause whose amount looks like a long number', () => {
    const note: Memory = { ...memo, id: 8, tipo: 'preference', topic_key: 'presupuesto', contenido: 'Cliente: autoriza un presupuesto de 1500000 CLP.' };
    render(<ClientMemories memories={[note]} compact />);

    expect(screen.getByText(/autoriza un presupuesto de 1500000 CLP/)).toBeInTheDocument();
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
