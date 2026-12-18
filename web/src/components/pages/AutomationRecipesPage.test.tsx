import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ApiError } from '../../api';
import { AutomationRecipesPage } from './AutomationRecipesPage';
import { ToastProvider } from '../primitives/Toast';
import type { AutomationInstallation, AutomationRecipe, MetaTemplateEntry, MetaTemplatesResponse } from '../../types';

const recipes: AutomationRecipe[] = [
  { recipe_id: 'appointment_confirmation', name: 'Confirmación de reserva', description: 'Envía un mensaje automático al confirmar una reserva.', category: 'reservas', trigger_kind: 'event', event_type: 'appointment.booked', channel_allowed: ['whatsapp'], recipient_target: 'customer', content: 'Tu visita quedó registrada.', cooldown_seconds: 0, parameters: [{ key: 'channel', label: 'Canal', type: 'channel', required: true, default: 'whatsapp' }] },
  { recipe_id: 'appointment_review_request', name: 'Pedir evaluación', description: 'Solicita una evaluación después de la visita.', category: 'postventa', trigger_kind: 'offset', event_type: 'appointment.review_due', channel_allowed: ['whatsapp'], recipient_target: 'customer', content: '¿Cómo estuvo tu visita?', cooldown_seconds: 0, parameters: [{ key: 'channel', label: 'Canal', type: 'channel', required: true, default: 'whatsapp' }, { key: 'days_after', label: 'Días después de la visita', type: 'number', required: true, default: 3 }] },
];
const adminRecipe: AutomationRecipe = {
  recipe_id: 'case_new_request', name: 'Nueva solicitud al equipo', description: 'Notifica automáticamente al equipo al recibir una nueva solicitud.', category: 'operacion', trigger_kind: 'event', event_type: 'case.created', channel_allowed: ['whatsapp', 'email'], recipient_target: 'admin', content: 'Nueva solicitud de un cliente en Lumat.', cooldown_seconds: 0,
  parameters: [
    { key: 'channel', label: 'Canal', type: 'channel', required: true, default: 'whatsapp' },
    { key: 'recipient_whatsapps', label: 'Teléfonos de WhatsApp', type: 'whatsapp_recipients', required: false, default: null },
    { key: 'recipient_emails', label: 'Correos electrónicos', type: 'email_recipients', required: false, default: null },
  ],
};
const installation: AutomationInstallation = { id: 8, recipe_id: recipes[0].recipe_id, parameters: { channel: 'whatsapp' }, enabled: false, created_by: 'ana', created_at: null, updated_at: null };
const adminInstallation: AutomationInstallation = { id: 10, recipe_id: adminRecipe.recipe_id, parameters: { channel: 'whatsapp', recipient_whatsapps: ['+56912345678', '+56987654321'] }, enabled: true, created_by: 'ana', created_at: null, updated_at: null };
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
const emptyMetaTemplates: MetaTemplatesResponse = { templates: [], last_synced_at: null };
const loadNoTemplates = async (): Promise<MetaTemplatesResponse> => emptyMetaTemplates;
const page = (
  loadInstallations = async () => ({ installations: [] as AutomationInstallation[] }),
  recipeList: AutomationRecipe[] = recipes,
  metaTemplates: MetaTemplatesResponse = emptyMetaTemplates,
  syncTemplates: () => Promise<MetaTemplatesResponse> = async () => metaTemplates,
  registerTemplate: (name: string) => Promise<{ ok: true; template: { id: number; event: string; channel: string; locale: string; version: number; content: string; required_variables: string[]; approved: boolean; smtp_allowed: boolean; created_at: string | null } }> = async () => { throw new ApiError(500, 'unexpected register call'); },
) => render(<ToastProvider><AutomationRecipesPage
  loadRecipes={async () => ({ recipes: recipeList })}
  loadInstallations={loadInstallations}
  loadMetaTemplates={async () => metaTemplates}
  syncMetaTemplates={syncTemplates}
  registerLocalTemplate={registerTemplate}
/></ToastProvider>);
const rowFor = (name: string) => {
  const article = screen.getByRole('heading', { name }).closest('article');
  if (!article) throw new Error(`No encontramos la fila de ${name}`);
  return article;
};

describe('AutomationRecipesPage', () => {
  afterEach(() => vi.restoreAllMocks());

  it('renders truthful catalog counts, descriptions, channels, and filters by search and category', async () => {
    page();
    expect(await screen.findByText(recipes[0].description)).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: 'Catálogo (2)' })).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: 'Instaladas (0)' })).toBeInTheDocument();
    expect(screen.getAllByText('WhatsApp')).toHaveLength(2);
    fireEvent.change(screen.getByRole('searchbox', { name: 'Buscar automatización' }), { target: { value: 'evaluación' } });
    await waitFor(() => expect(screen.queryByText('Confirmación de reserva')).not.toBeInTheDocument());
    expect(screen.queryByText('Confirmación de reserva')).not.toBeInTheDocument();
    expect(screen.getByText('Pedir evaluación')).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Categoría'), { target: { value: 'reservas' } });
    expect(screen.queryByText('Pedir evaluación')).not.toBeInTheDocument();
    expect(screen.getByText('No encontramos automatizaciones')).toBeInTheDocument();
  });

  it('creates a catalog installation from the configuration dialog', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      if (String(input).endsWith('/automation-installations') && init?.method === 'POST') return json({ installation }, 201);
      return json(String(input).endsWith('/automation-recipes') ? { recipes } : { installations: [] });
    });
    page();
    fireEvent.click((await screen.findAllByRole('button', { name: '+ Configurar' }))[0]);
    expect(screen.getByRole('dialog')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Configurar' }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/panel/api/automation-installations', expect.objectContaining({ method: 'POST', body: JSON.stringify({ recipe_id: recipes[0].recipe_id, parameters: { channel: 'whatsapp' } }) })));
    expect(await screen.findByText('Automatización configurada.', { selector: '.toast__message' })).toBeInTheDocument();
  });

  it('surfaces a failed configuration inside the open dialog', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      if (String(input).endsWith('/automation-installations') && init?.method === 'POST') return json({ detail: 'No se pudo instalar.' }, 400);
      return json(String(input).endsWith('/automation-recipes') ? { recipes } : { installations: [] });
    });
    page();
    fireEvent.click((await screen.findAllByRole('button', { name: '+ Configurar' }))[0]);
    fireEvent.click(screen.getByRole('button', { name: 'Configurar' }));
    const dialog = await screen.findByRole('dialog');
    expect(await within(dialog).findByText('No se guardaron los cambios')).toBeInTheDocument();
    expect(within(dialog).getByText('No se pudo instalar.')).toBeInTheDocument();
  });

  it('edits parameters and toggles an installed recipe', async () => {
    let enabled = false;
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const path = String(input);
      if (path.endsWith('/automation-recipes')) return json({ recipes });
      if (path.endsWith('/automation-installations/8/enable')) { enabled = true; return json({ ok: true, installation: { ...installation, enabled } }); }
      if (init?.method === 'PATCH') return json({ installation: { ...installation, parameters: { channel: 'whatsapp', days_after: 5 } } });
      return json({ installations: [{ ...installation, enabled }] });
    });
    page(async () => ({ installations: [installation] }));
    fireEvent.click(screen.getByRole('button', { name: /Ver instaladas/ }));
    await waitFor(() => expect(screen.getByRole('tab', { name: 'Instaladas (1)' })).toHaveAttribute('aria-selected', 'true'));
    fireEvent.click(screen.getByRole('button', { name: 'Editar' }));
    fireEvent.change(screen.getByLabelText('Canal'), { target: { value: 'whatsapp' } });
    fireEvent.click(screen.getByRole('button', { name: 'Guardar cambios' }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/panel/api/automation-installations/8', expect.objectContaining({ method: 'PATCH' })));
    fireEvent.click(await screen.findByRole('button', { name: 'Activar' }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/panel/api/automation-installations/8/enable', expect.objectContaining({ method: 'POST' })));
    expect(await screen.findByText('Automatización activada.', { selector: '.toast__message' })).toBeInTheDocument();
  });

  it('shows loading, denied, retryable error, and honest empty installed states', async () => {
    let resolveRecipes!: (value: { recipes: typeof recipes }) => void;
    const loading = render(<AutomationRecipesPage loadRecipes={() => new Promise((resolve) => { resolveRecipes = resolve; })} loadInstallations={async () => ({ installations: [] })} loadMetaTemplates={loadNoTemplates} />);
    expect(screen.getByRole('status', { name: 'Cargando el catálogo' })).toBeInTheDocument();
    resolveRecipes({ recipes });
    fireEvent.click(screen.getByRole('button', { name: /Ver instaladas/ }));
    expect(await screen.findByText('Aún no hay automatizaciones instaladas')).toBeInTheDocument();
    loading.unmount();

    const denied = render(<AutomationRecipesPage loadRecipes={async () => { throw new ApiError(403, 'Forbidden'); }} loadInstallations={async () => ({ installations: [] })} loadMetaTemplates={loadNoTemplates} />);
    expect(await screen.findByText('No tienes permiso para ver estas automatizaciones')).toBeInTheDocument();
    denied.unmount();

    let attempts = 0;
    render(<AutomationRecipesPage loadRecipes={async () => { attempts += 1; throw new Error('network'); }} loadInstallations={async () => ({ installations: [] })} loadMetaTemplates={loadNoTemplates} />);
    expect(await screen.findByText('No pudimos cargar el catálogo')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Reintentar' }));
    await waitFor(() => expect(attempts).toBe(2));
  });

  it('previews impact and confirms deactivation without invoking removal', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, _init) => {
      const path = String(input);
      if (path.endsWith('/automation-recipes')) return json({ recipes });
      if (path.endsWith('/impact')) return json({ cancelled: 3, in_flight: 2 });
      if (path.endsWith('/disable')) return json({ ok: true, installation: { ...installation, enabled: false }, cancelled: 2, in_flight: 1 });
      return json({ installations: [ { ...installation, enabled: true } ] });
    });
    page(async () => ({ installations: [{ ...installation, enabled: true }] }));
    fireEvent.click(screen.getByRole('button', { name: /Ver instaladas/ }));
    await waitFor(() => expect(screen.getByRole('tab', { name: 'Instaladas (1)' })).toHaveAttribute('aria-selected', 'true'));
    fireEvent.click(screen.getByRole('button', { name: 'Desactivar' }));
    const dialog = await screen.findByRole('dialog', { name: /Desactivar Confirmación de reserva/ });
    expect(within(dialog).getByText(/Se cancelarán 3 operaciones pendientes o reintentables/)).toBeInTheDocument();
    expect(within(dialog).getByText(/2 envíos en curso podrían completarse/)).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Confirmar desactivación' }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/panel/api/automation-installations/8/disable', expect.objectContaining({ method: 'POST' })));
    expect(fetchMock).not.toHaveBeenCalledWith('/panel/api/automation-installations/8', expect.objectContaining({ method: 'DELETE' }));
    expect(await screen.findByText(/Automatización desactivada\. Se cancelaron 2 operaciones; 1 envío en curso podría completarse\./, { selector: '.toast__message' })).toBeInTheDocument();
  });

  it('uninstalls an installed recipe after confirmation and refreshes the list', async () => {
    let deleted = false;
    const calls: string[] = [];
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const path = String(input);
      if (path.endsWith('/automation-recipes')) return json({ recipes });
      if (path.endsWith('/impact')) return json({ cancelled: 2, in_flight: 1 });
      if (init?.method === 'DELETE') { deleted = true; calls.push(`${path}:${init.method}`); return json({ ok: true, cancelled: 2, in_flight: 1 }); }
      return json({ installations: deleted ? [] : [installation] });
    });
    render(<ToastProvider><AutomationRecipesPage loadRecipes={async () => ({ recipes })} loadInstallations={async () => ({ installations: deleted ? [] : [installation] })} loadMetaTemplates={loadNoTemplates} /></ToastProvider>);
    fireEvent.click(screen.getByRole('button', { name: /Ver instaladas/ }));
    await waitFor(() => expect(screen.getByRole('tab', { name: 'Instaladas (1)' })).toHaveAttribute('aria-selected', 'true'));
    fireEvent.click(screen.getByRole('button', { name: 'Quitar' }));
    const dialog = await screen.findByRole('dialog', { name: /Quitar Confirmación de reserva/ });
    expect(within(dialog).getByText(/Se cancelarán 2 operaciones pendientes o reintentables/)).toBeInTheDocument();
    expect(within(dialog).getByText(/1 envío en curso podría completarse/)).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Quitar' }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/panel/api/automation-installations/8', expect.objectContaining({ method: 'DELETE' })));
    expect(calls).toEqual(['/panel/api/automation-installations/8:DELETE']);
    expect(await screen.findByText(/Automatización quitada\. Se cancelaron 2 operaciones; 1 envío en curso podría completarse\./, { selector: '.toast__message' })).toBeInTheDocument();
    await waitFor(() => expect(screen.getByText('Aún no hay automatizaciones instaladas')).toBeInTheDocument());
  });

  it('edits multiple whatsapp recipients, removes a row, and submits recipient_whatsapps as an array', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      if (String(input).endsWith('/automation-installations') && init?.method === 'POST') return json({ installation: { ...adminInstallation, id: 21, parameters: { channel: 'whatsapp', recipient_whatsapps: ['+56 9 8765 4321', '+56 9 1111 2222'] } } }, 201);
      const path = String(input);
      return json(path.endsWith('/automation-recipes') ? { recipes: [recipes[0], adminRecipe] } : { installations: [] });
    });
    page(undefined, [recipes[0], adminRecipe]);
    await screen.findByRole('heading', { name: adminRecipe.name });
    fireEvent.click(within(rowFor(adminRecipe.name)).getByRole('button', { name: '+ Configurar' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('Teléfonos de WhatsApp')).toBeInTheDocument();
    expect(within(dialog).queryByLabelText('Correo 1')).not.toBeInTheDocument();
    fireEvent.change(within(dialog).getByLabelText('Teléfono 1'), { target: { value: '+56 9 1234 5678' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Agregar teléfono' }));
    fireEvent.change(within(dialog).getByLabelText('Teléfono 2'), { target: { value: '+56 9 8765 4321' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Quitar teléfono 1' }));
    expect(within(dialog).queryByLabelText('Teléfono 2')).not.toBeInTheDocument();
    expect(within(dialog).getByLabelText('Teléfono 1')).toHaveValue('+56 9 8765 4321');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Agregar teléfono' }));
    fireEvent.change(within(dialog).getByLabelText('Teléfono 2'), { target: { value: '+56 9 1111 2222' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Configurar' }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/panel/api/automation-installations', expect.objectContaining({
      method: 'POST',
      body: JSON.stringify({ recipe_id: adminRecipe.recipe_id, parameters: { channel: 'whatsapp', recipient_whatsapps: ['+56 9 8765 4321', '+56 9 1111 2222'] } }),
    })));
  });

  it('swaps the recipients editor when the channel changes and omits the other channel list', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      if (String(input).endsWith('/automation-installations') && init?.method === 'POST') return json({ installation: { ...adminInstallation, id: 22, parameters: { channel: 'email', recipient_emails: ['ops@example.com', 'team@example.com'] } } }, 201);
      const path = String(input);
      return json(path.endsWith('/automation-recipes') ? { recipes: [recipes[0], adminRecipe] } : { installations: [] });
    });
    page(undefined, [recipes[0], adminRecipe]);
    await screen.findByRole('heading', { name: adminRecipe.name });
    fireEvent.click(within(rowFor(adminRecipe.name)).getByRole('button', { name: '+ Configurar' }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.change(within(dialog).getByLabelText('Teléfono 1'), { target: { value: '+56 9 1234 5678' } });
    fireEvent.change(within(dialog).getByLabelText('Canal'), { target: { value: 'email' } });
    expect(within(dialog).queryByLabelText('Teléfono 1')).not.toBeInTheDocument();
    expect(within(dialog).getByText('Correos electrónicos')).toBeInTheDocument();
    fireEvent.change(within(dialog).getByLabelText('Correo 1'), { target: { value: 'ops@example.com' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Agregar correo' }));
    fireEvent.change(within(dialog).getByLabelText('Correo 2'), { target: { value: 'team@example.com' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Configurar' }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/panel/api/automation-installations', expect.objectContaining({ method: 'POST' })));
    const postCall = fetchMock.mock.calls.find(([input, init]) => String(input).endsWith('/automation-installations') && init?.method === 'POST');
    const body = JSON.parse(String(postCall?.[1]?.body)) as { parameters: Record<string, unknown> };
    expect(body.parameters).toEqual({ channel: 'email', recipient_emails: ['ops@example.com', 'team@example.com'] });
    expect(body.parameters).not.toHaveProperty('recipient_whatsapps');
  });

  it('does not render a recipients editor for customer-targeted recipes', async () => {
    page();
    fireEvent.click((await screen.findAllByRole('button', { name: '+ Configurar' }))[0]);
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).queryByText('Teléfonos de WhatsApp')).not.toBeInTheDocument();
    expect(within(dialog).queryByText('Correos electrónicos')).not.toBeInTheDocument();
    expect(within(dialog).queryByRole('button', { name: /Agregar (teléfono|correo)/ })).not.toBeInTheDocument();
    expect(within(dialog).queryByLabelText(/^(Teléfono|Correo) \d+$/)).not.toBeInTheDocument();
  });

  it('keeps non-recipient parameters in the payload', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      if (String(input).endsWith('/automation-installations') && init?.method === 'POST') return json({ installation: { ...installation, id: 23, recipe_id: recipes[1].recipe_id, parameters: { channel: 'whatsapp', days_after: 5 } } }, 201);
      const path = String(input);
      return json(path.endsWith('/automation-recipes') ? { recipes } : { installations: [] });
    });
    page();
    await screen.findByRole('heading', { name: recipes[1].name });
    fireEvent.click(within(rowFor(recipes[1].name)).getByRole('button', { name: '+ Configurar' }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.change(within(dialog).getByLabelText('Días después de la visita'), { target: { value: '5' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Configurar' }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/panel/api/automation-installations', expect.objectContaining({
      method: 'POST',
      body: JSON.stringify({ recipe_id: recipes[1].recipe_id, parameters: { channel: 'whatsapp', days_after: 5 } }),
    })));
  });

  it('shows «Va a» with configured recipients and the dynamic customer', async () => {
    page(async () => ({ installations: [installation, adminInstallation] }), [recipes[0], adminRecipe]);
    await screen.findByRole('heading', { name: adminRecipe.name });
    const catalogAdmin = within(rowFor(adminRecipe.name));
    expect(catalogAdmin.getByText('Va a')).toBeInTheDocument();
    expect(catalogAdmin.getByText('+56912345678')).toBeInTheDocument();
    expect(catalogAdmin.getByText('+56987654321')).toBeInTheDocument();
    expect(within(rowFor(recipes[0].name)).getByText('el cliente')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Ver instaladas/ }));
    await waitFor(() => expect(screen.getByRole('tab', { name: 'Instaladas (2)' })).toHaveAttribute('aria-selected', 'true'));
    await screen.findByRole('heading', { name: adminRecipe.name });
    const installedAdmin = within(rowFor(adminRecipe.name));
    expect(installedAdmin.getByText('Va a')).toBeInTheDocument();
    expect(installedAdmin.getByText('+56912345678')).toBeInTheDocument();
    expect(installedAdmin.getByText('+56987654321')).toBeInTheDocument();
    const installedCustomer = within(rowFor(recipes[0].name));
    expect(installedCustomer.getByText('Va a')).toBeInTheDocument();
    expect(installedCustomer.getByText('el cliente')).toBeInTheDocument();
  });

  it('blocks activating an incomplete installation, then edits recipients and activates it', async () => {
    let current: AutomationInstallation = { id: 11, recipe_id: adminRecipe.recipe_id, parameters: { channel: 'whatsapp' }, enabled: false, created_by: 'ana', created_at: null, updated_at: null };
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const path = String(input);
      if (path.endsWith('/automation-recipes')) return json({ recipes: [recipes[0], adminRecipe] });
      if (path.endsWith('/automation-installations/11/enable') && init?.method === 'POST') { current = { ...current, enabled: true }; return json({ ok: true, installation: current }); }
      if (path.endsWith('/automation-installations/11') && init?.method === 'PATCH') {
        const body = JSON.parse(String(init.body)) as { parameters: Record<string, unknown> };
        current = { ...current, parameters: body.parameters };
        return json({ installation: current });
      }
      return json({ installations: [current] });
    });
    page(async () => ({ installations: [current] }), [recipes[0], adminRecipe]);
    fireEvent.click(screen.getByRole('button', { name: /Ver instaladas/ }));
    await waitFor(() => expect(screen.getByRole('tab', { name: 'Instaladas (1)' })).toHaveAttribute('aria-selected', 'true'));
    await screen.findByRole('heading', { name: adminRecipe.name });
    const installedRow = within(rowFor(adminRecipe.name));
    expect(installedRow.getByRole('button', { name: 'Activar' })).toBeDisabled();
    expect(installedRow.getByText('Agrega al menos un destinatario para poder activar esta automatización.')).toBeInTheDocument();
    expect(installedRow.getByText('Sin destinatarios configurados')).toBeInTheDocument();
    fireEvent.click(installedRow.getByRole('button', { name: 'Editar' }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.change(within(dialog).getByLabelText('Teléfono 1'), { target: { value: '+56912345678' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Guardar cambios' }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/panel/api/automation-installations/11', expect.objectContaining({
      method: 'PATCH',
      body: JSON.stringify({ parameters: { channel: 'whatsapp', recipient_whatsapps: ['+56912345678'] } }),
    })));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    await screen.findByRole('heading', { name: adminRecipe.name });
    await waitFor(() => expect(within(rowFor(adminRecipe.name)).getByRole('button', { name: 'Activar' })).toBeEnabled());
    const refreshedRow = within(rowFor(adminRecipe.name));
    expect(refreshedRow.getByText('+56912345678')).toBeInTheDocument();
    expect(refreshedRow.queryByText('Agrega al menos un destinatario para poder activar esta automatización.')).not.toBeInTheDocument();
    fireEvent.click(refreshedRow.getByRole('button', { name: 'Activar' }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/panel/api/automation-installations/11/enable', expect.objectContaining({ method: 'POST' })));
    expect(await screen.findByText('Automatización activada.', { selector: '.toast__message' })).toBeInTheDocument();
  });

  it('surfaces a backend 409 activation rejection clearly', async () => {
    const completeInstallation: AutomationInstallation = { ...adminInstallation, id: 12, enabled: false, parameters: { channel: 'whatsapp', recipient_whatsapps: ['+56912345678'] } };
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const path = String(input);
      if (path.endsWith('/automation-recipes')) return json({ recipes: [recipes[0], adminRecipe] });
      if (path.endsWith('/automation-installations/12/enable') && init?.method === 'POST') return json({ detail: 'recipient configuration is incomplete: parameter recipient_whatsapps is required for channel whatsapp' }, 409);
      return json({ installations: [completeInstallation] });
    });
    page(async () => ({ installations: [completeInstallation] }), [recipes[0], adminRecipe]);
    fireEvent.click(screen.getByRole('button', { name: /Ver instaladas/ }));
    await waitFor(() => expect(screen.getByRole('tab', { name: 'Instaladas (1)' })).toHaveAttribute('aria-selected', 'true'));
    await screen.findByRole('heading', { name: adminRecipe.name });
    const installedRow = within(rowFor(adminRecipe.name));
    const activate = installedRow.getByRole('button', { name: 'Activar' });
    expect(activate).toBeEnabled();
    fireEvent.click(activate);
    expect(await screen.findByText('La configuración de destinatarios está incompleta. Edita la automatización, agrega al menos un destinatario para el canal y vuelve a activarla.')).toBeInTheDocument();
  });

  it('keeps the uninstall dialog open and surfaces the error when removal fails', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const path = String(input);
      if (path.endsWith('/automation-recipes')) return json({ recipes });
      if (path.endsWith('/impact')) return json({ cancelled: 0, in_flight: 0 });
      if (init?.method === 'DELETE') return json({ detail: 'No se pudo quitar.' }, 409);
      return json({ installations: [installation] });
    });
    page(async () => ({ installations: [installation] }));
    fireEvent.click(screen.getByRole('button', { name: /Ver instaladas/ }));
    await waitFor(() => expect(screen.getByRole('tab', { name: 'Instaladas (1)' })).toHaveAttribute('aria-selected', 'true'));
    fireEvent.click(screen.getByRole('button', { name: 'Quitar' }));
    const dialog = await screen.findByRole('dialog', { name: /Quitar Confirmación de reserva/ });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Quitar' }));
    expect(await within(dialog).findByText('No se pudo quitar.')).toBeInTheDocument();
    expect(screen.getByRole('dialog', { name: /Quitar Confirmación de reserva/ })).toBeInTheDocument();
  });
});

const metaEntry = (overrides: Partial<MetaTemplateEntry> = {}): MetaTemplateEntry => ({
  id: 1,
  name: 'appointment_confirmation',
  language: 'es',
  category: 'UTILITY',
  status: 'APPROVED',
  meta_template_id: '2230318677827794',
  rejected_reason: null,
  header: 'Confirmación',
  body: 'Hola {{1}} {{2}}',
  variable_count: 2,
  last_synced_at: '2026-12-17T12:00:00Z',
  created_at: null,
  updated_at: null,
  missing: false,
  extra: false,
  event: 'appointment.confirmation',
  setting_key: 'notify.confirmation_template_name',
  consumer: 'appointment_confirmation',
  parameters: ['fecha', 'hora'],
  renderer: true,
  registry: { present: false, approved: false, version: null, id: null },
  ...overrides,
});

const syncedMetaTemplates: MetaTemplatesResponse = {
  last_synced_at: '2026-12-17T12:00:00Z',
  templates: [
    metaEntry(),
    metaEntry({ id: 2, name: 'appointment_cancellation', category: 'MARKETING', meta_template_id: '1083995451177777', event: 'appointment.cancellation', setting_key: 'notify.cancellation_template_name', consumer: 'appointment_cancellation', registry: { present: true, approved: true, version: 1, id: 5 } }),
    metaEntry({ id: 3, name: 'appointment_no_show', status: 'PENDING', event: 'appointment.no_show', consumer: 'appointment_no_show', parameters: ['nombre', 'fecha', 'hora'] }),
    metaEntry({ id: null, name: 'case_new_request', language: null, category: null, status: null, meta_template_id: null, variable_count: null, last_synced_at: null, missing: true, event: 'case.new_request', setting_key: 'notify.case_new_request_template_name', consumer: 'case_new_request', parameters: ['nombre', 'telefono'] }),
    metaEntry({ id: 4, name: 'emergency_alert', language: null, category: null, status: null, meta_template_id: null, variable_count: null, last_synced_at: null, missing: true, event: null, setting_key: null, consumer: 'emergency', parameters: ['telefono', 'ubicacion', 'contexto'], renderer: false }),
    metaEntry({ id: 5, name: 'appointment_rescheduled', category: 'MARKETING', meta_template_id: '1103923309199709', event: null, setting_key: null, consumer: 'retired', parameters: ['fecha', 'hora'], renderer: false }),
    metaEntry({ id: 6, name: 'en_route', event: null, setting_key: 'notify.en_route_template_name', consumer: 'visit_actions', parameters: ['nombre', 'tecnico', 'fecha', 'hora'], renderer: false }),
    metaEntry({ id: 7, name: 'hello_world', language: 'en_US', category: 'MARKETING', meta_template_id: '999', event: null, setting_key: null, consumer: null, parameters: [], renderer: false, extra: true, variable_count: 0 }),
  ],
};

const templateRecipes: AutomationRecipe[] = [
  ...recipes,
  { ...recipes[0], recipe_id: 'appointment_cancellation', name: 'Aviso de cancelación' },
];

const templateTable = (): HTMLElement => {
  const table = document.querySelector('.table-card__desktop');
  if (!table) throw new Error('No encontramos la tabla de plantillas');
  return table as HTMLElement;
};

const templateRow = (name: string, scope: ParentNode = templateTable()): HTMLElement => {
  const row = Array.from(scope.querySelectorAll('tbody tr')).find((candidate) => candidate.textContent?.includes(name));
  if (!row) throw new Error(`No encontramos la fila de ${name}`);
  return row as HTMLElement;
};

const openTemplates = async () => {
  const user = userEvent.setup();
  await user.click(screen.getByRole('tab', { name: 'Plantillas' }));
  await waitFor(() => expect(screen.getByRole('tab', { name: 'Plantillas' })).toHaveAttribute('aria-selected', 'true'));
};

describe('AutomationRecipesPage — Plantillas de Meta', () => {
  afterEach(() => vi.restoreAllMocks());

  it('renders the Meta template table with categories, ordered variables, consumers, local registry status, missing rows and extras', async () => {
    page(undefined, templateRecipes, syncedMetaTemplates);
    await screen.findByRole('heading', { name: recipes[0].name });
    await openTemplates();

    const table = templateTable();
    const confirmation = templateRow('appointment_confirmation', table);
    expect(within(confirmation).getByText('Utility')).toBeInTheDocument();
    expect(within(confirmation).getByText('es')).toBeInTheDocument();
    expect(within(confirmation).getByText('APPROVED')).toBeInTheDocument();
    expect(within(confirmation).getByText('Confirmación de reserva')).toBeInTheDocument();
    expect(within(confirmation).getByText('Sin registro local')).toBeInTheDocument();
    const variables = Array.from(confirmation.querySelectorAll('.automation-recipes__template-var')).map((chip) => chip.textContent);
    expect(variables).toEqual(['{{1}} fecha', '{{2}} hora']);
    expect(confirmation.querySelector('time')).toHaveAttribute('datetime', '2026-12-17T12:00:00Z');
    expect(within(confirmation).getByRole('button', { name: 'Registrar local' })).toBeEnabled();

    const cancellation = templateRow('appointment_cancellation');
    expect(within(cancellation).getByText('Marketing')).toBeInTheDocument();
    expect(within(cancellation).getByText('Registrada')).toBeInTheDocument();
    expect(within(cancellation).queryByRole('button', { name: 'Registrar local' })).not.toBeInTheDocument();

    const noShow = templateRow('appointment_no_show');
    expect(within(noShow).getByText('PENDING')).toBeInTheDocument();
    expect(Array.from(noShow.querySelectorAll('.automation-recipes__template-var')).map((chip) => chip.textContent)).toEqual(['{{1}} nombre', '{{2}} fecha', '{{3}} hora']);
    expect(within(noShow).queryByRole('button', { name: 'Registrar local' })).not.toBeInTheDocument();

    const missing = templateRow('case_new_request');
    expect(within(missing).getByText('No existe en Meta')).toBeInTheDocument();
    expect(within(missing).getByText('Sin sincronizar')).toBeInTheDocument();
    expect(within(missing).queryByRole('button', { name: 'Registrar local' })).not.toBeInTheDocument();
    expect(screen.getByText(/Faltan: case_new_request, emergency_alert\./)).toBeInTheDocument();

    const retired = templateRow('appointment_rescheduled');
    expect(within(retired).getByText('retired')).toBeInTheDocument();
    expect(within(retired).queryByRole('button', { name: 'Registrar local' })).not.toBeInTheDocument();
    expect(within(templateRow('en_route')).getByText('visit_actions')).toBeInTheDocument();
    expect(within(templateRow('emergency_alert')).getByText('emergency')).toBeInTheDocument();
    expect(within(templateRow('en_route')).queryByRole('button', { name: 'Registrar local' })).not.toBeInTheDocument();

    const extra = templateRow('hello_world');
    expect(within(extra).getByText('Adicional en Meta')).toBeInTheDocument();
    expect(within(extra).getByText('Marketing')).toBeInTheDocument();
    const mobileCards = document.querySelector('.automation-recipes__template-cards');
    expect(mobileCards?.querySelectorAll('.automation-recipes__template-card')).toHaveLength(syncedMetaTemplates.templates.length);
  });

  it('shows an empty call-to-action before the first sync and updates the table after a successful sync', async () => {
    let finishSync!: (value: MetaTemplatesResponse) => void;
    const sync = vi.fn(() => new Promise<MetaTemplatesResponse>((resolve) => { finishSync = resolve; }));
    page(undefined, templateRecipes, emptyMetaTemplates, sync);
    await screen.findByRole('heading', { name: recipes[0].name });
    await openTemplates();

    expect(screen.getByText('Aún no sincronizaste las plantillas de Meta')).toBeInTheDocument();
    const action = screen.getByRole('button', { name: 'Actualizar estado' });
    fireEvent.click(action);
    expect(sync).toHaveBeenCalledTimes(1);
    const busy = screen.getByRole('button', { name: 'Actualizando…' });
    expect(busy).toBeDisabled();

    finishSync(syncedMetaTemplates);
    expect(await screen.findByText('Estado de plantillas actualizado.', { selector: '.toast__message' })).toBeInTheDocument();
    expect(await screen.findByRole('heading', { name: /Plantillas de Meta/ })).toBeInTheDocument();
    expect(within(templateRow('appointment_confirmation', templateTable())).getByText('APPROVED')).toBeInTheDocument();
    expect(screen.queryByText('Aún no sincronizaste las plantillas de Meta')).not.toBeInTheDocument();
  });

  it('surfaces the backend detail when sync fails and keeps the current state', async () => {
    const sync = vi.fn(async (): Promise<MetaTemplatesResponse> => {
      throw new ApiError(503, 'META_WABA_ID and META_TEMPLATES_ACCESS_TOKEN are required to read Meta templates');
    });
    page(undefined, templateRecipes, emptyMetaTemplates, sync);
    await screen.findByRole('heading', { name: recipes[0].name });
    await openTemplates();
    fireEvent.click(screen.getByRole('button', { name: 'Actualizar estado' }));

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('No pudimos actualizar el estado de las plantillas');
    expect(alert).toHaveTextContent('META_WABA_ID and META_TEMPLATES_ACCESS_TOKEN are required to read Meta templates');
    expect(screen.getByText('Aún no sincronizaste las plantillas de Meta')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Actualizar estado' })).toBeEnabled();
  });

  it('registers an APPROVED template locally, refreshes its local status and hides the action', async () => {
    const register = vi.fn(async () => ({
      ok: true as const,
      template: { id: 9, event: 'appointment.confirmation', channel: 'whatsapp', locale: 'es', version: 1, content: 'Hola {fecha} {hora}', required_variables: ['fecha', 'hora'], approved: true, smtp_allowed: true, created_at: null },
    }));
    page(undefined, templateRecipes, syncedMetaTemplates, undefined, register);
    await screen.findByRole('heading', { name: recipes[0].name });
    await openTemplates();

    const row = templateRow('appointment_confirmation');
    fireEvent.click(within(row).getByRole('button', { name: 'Registrar local' }));
    expect(await screen.findByText('Plantilla registrada localmente.', { selector: '.toast__message' })).toBeInTheDocument();
    expect(register).toHaveBeenCalledWith('appointment_confirmation');
    await waitFor(() => expect(within(templateRow('appointment_confirmation')).getByText('Registrada')).toBeInTheDocument());
    expect(within(templateRow('appointment_confirmation')).queryByRole('button', { name: 'Registrar local' })).not.toBeInTheDocument();
  });

  it('shows the register-local error beside the row and keeps the action available', async () => {
    const register = vi.fn(async () => {
      throw new ApiError(422, 'meta template appointment_confirmation is not APPROVED in Meta (status: PENDING)');
    });
    page(undefined, templateRecipes, syncedMetaTemplates, undefined, register);
    await screen.findByRole('heading', { name: recipes[0].name });
    await openTemplates();

    const row = templateRow('appointment_confirmation');
    fireEvent.click(within(row).getByRole('button', { name: 'Registrar local' }));
    expect(await within(templateRow('appointment_confirmation')).findByRole('alert')).toHaveTextContent('meta template appointment_confirmation is not APPROVED in Meta (status: PENDING)');
    expect(within(templateRow('appointment_confirmation')).getByRole('button', { name: 'Registrar local' })).toBeEnabled();
    expect(within(templateRow('appointment_confirmation')).queryByText('Registrada')).not.toBeInTheDocument();
  });

  it('renders loading, retryable error and forbidden states for the Plantillas tab', async () => {
    let resolveTemplates!: (value: MetaTemplatesResponse) => void;
    const loading = render(<AutomationRecipesPage
      loadRecipes={async () => ({ recipes })}
      loadInstallations={async () => ({ installations: [] })}
      loadMetaTemplates={() => new Promise((resolve) => { resolveTemplates = resolve; })}
    />);
    await screen.findByRole('heading', { name: recipes[0].name });
    await openTemplates();
    expect(screen.getByRole('status', { name: 'Cargando las plantillas de Meta' })).toBeInTheDocument();
    resolveTemplates(syncedMetaTemplates);
    await waitFor(() => expect(templateTable()).toBeInTheDocument());
    expect(await within(templateTable()).findByText('appointment_confirmation')).toBeInTheDocument();
    loading.unmount();

    const denied = render(<ToastProvider><AutomationRecipesPage
      loadRecipes={async () => ({ recipes })}
      loadInstallations={async () => ({ installations: [] })}
      loadMetaTemplates={async () => { throw new ApiError(403, 'Forbidden'); }}
    /></ToastProvider>);
    await screen.findByRole('heading', { name: recipes[0].name });
    await openTemplates();
    expect(await screen.findByText('No tienes permiso para ver las plantillas de Meta')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Actualizar estado' })).not.toBeInTheDocument();
    denied.unmount();

    let attempts = 0;
    render(<ToastProvider><AutomationRecipesPage
      loadRecipes={async () => ({ recipes })}
      loadInstallations={async () => ({ installations: [] })}
      loadMetaTemplates={async () => { attempts += 1; throw new Error('network'); }}
    /></ToastProvider>);
    await screen.findByRole('heading', { name: recipes[0].name });
    await openTemplates();
    expect(await screen.findByText('No pudimos cargar las plantillas de Meta')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Reintentar' }));
    await waitFor(() => expect(attempts).toBe(2));
  });

  it('highlights a stale snapshot when the last sync is older than a day', async () => {
    page(undefined, templateRecipes, { ...syncedMetaTemplates, last_synced_at: '2020-01-01T12:00:00Z' });
    await screen.findByRole('heading', { name: recipes[0].name });
    await openTemplates();
    expect(await screen.findByText('Estado de plantillas desactualizado')).toBeInTheDocument();
  });

  it('does not render the retired appointment_rescheduled recipe in the catalog', async () => {
    page();
    await screen.findByRole('heading', { name: recipes[0].name });
    expect(screen.queryByText('Reprogramación de visita')).not.toBeInTheDocument();
    expect(screen.getByRole('tab', { name: 'Catálogo (2)' })).toBeInTheDocument();
  });
});
