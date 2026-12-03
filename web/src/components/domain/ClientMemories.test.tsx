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
    // The memo can span several conversations, so naming one of them would be a guess.
    expect(screen.queryByText(/CONVERSACIÓN/i)).not.toBeInTheDocument();
    expect(document.querySelector('.client-memories__memo small')).toBeNull();
  });

  it('renders the memo as readable text instead of one bold block', () => {
    render(<ClientMemories memories={[memo]} compact />);

    const memoText = document.querySelector('.client-memories__memo-text');
    expect(memoText?.tagName).toBe('P');
    expect(document.querySelector('.client-memories__memo > strong')).toBeNull();
    // Paragraph breaks survive: the text keeps its newline instead of being collapsed.
    expect(memoText?.textContent).toBe(memo.contenido);
    expect(memoText?.textContent).toContain('\n');
  });
});
