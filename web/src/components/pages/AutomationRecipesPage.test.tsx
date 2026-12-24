import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ApiError } from '../../api';
import { AutomationRecipesPage } from './AutomationRecipesPage';
import { ToastProvider } from '../primitives/Toast';
import type { AutomationInstallation, AutomationPreviewResponse, AutomationRecipe, AuthorizedRecipientsResponse, AuthorizedTestRecipient, MetaTemplateEntry, MetaTemplatesResponse, NotificationOperation, NotificationOperationAttempt, NotificationOperationChannel, NotificationOperationsResponse, NotificationOperationStatus, NotificationRecipientsResponse } from '../../types';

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
const adminRecipeWithInheritance: AutomationRecipe = {
  ...adminRecipe,
  parameters: [
    ...adminRecipe.parameters,
    { key: 'recipient_source', label: 'Origen de destinatarios', type: 'recipient_source', required: false, default: 'own' },
    { key: 'recipient_category', label: 'Categoría de destinatarios globales', type: 'recipient_category', required: false, default: null, choices: [{ value: 'operational', label: 'Alertas operativas' }] } as AutomationRecipe['parameters'][number],
  ],
};
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
const emptyMetaTemplates: MetaTemplatesResponse = { templates: [], last_synced_at: null };
const loadNoTemplates = async (): Promise<MetaTemplatesResponse> => emptyMetaTemplates;
const page = (
  loadInstallations = async () => ({ installations: [] as AutomationInstallation[] }),
  recipeList: AutomationRecipe[] = recipes,
  metaTemplates: MetaTemplatesResponse = emptyMetaTemplates,
  syncTemplates: () => Promise<MetaTemplatesResponse> = async () => metaTemplates,
  registerTemplate: (name: string) => Promise<{ ok: true; template: { id: number; event: string; channel: string; locale: string; version: number; content: string; required_variables: string[]; approved: boolean; smtp_allowed: boolean; created_at: string | null } }> = async () => { throw new ApiError(500, 'unexpected register call'); },
  notificationRecipients?: NotificationRecipientsResponse,
) => render(<ToastProvider><AutomationRecipesPage
  loadRecipes={async () => ({ recipes: recipeList })}
  loadInstallations={loadInstallations}
  loadMetaTemplates={async () => metaTemplates}
  syncMetaTemplates={syncTemplates}
  registerLocalTemplate={registerTemplate}
  loadNotificationOperations={async () => ({ operations: [] })}
  loadNotificationRecipients={notificationRecipients ? async () => notificationRecipients : undefined}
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
      body: JSON.stringify({ recipe_id: adminRecipe.recipe_id, parameters: { channels: ['whatsapp'], send_modality: 'single', recipient_whatsapps: ['+56 9 8765 4321', '+56 9 1111 2222'] } }),
    })));
  });

  it('enables channels independently, keeps a recipient list per channel and omits disabled channel lists', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      if (String(input).endsWith('/automation-installations') && init?.method === 'POST') return json({ installation: { ...adminInstallation, id: 22, parameters: { channels: ['whatsapp', 'email'], send_modality: 'simultaneous', recipient_whatsapps: ['+56 9 1234 5678'], recipient_emails: ['ops@example.com', 'team@example.com'] } } }, 201);
      const path = String(input);
      return json(path.endsWith('/automation-recipes') ? { recipes: [recipes[0], adminRecipe] } : { installations: [] });
    });
    page(undefined, [recipes[0], adminRecipe]);
    await screen.findByRole('heading', { name: adminRecipe.name });
    fireEvent.click(within(rowFor(adminRecipe.name)).getByRole('button', { name: '+ Configurar' }));
    const dialog = await screen.findByRole('dialog');
    const whatsappToggle = within(dialog).getByRole('checkbox', { name: 'WhatsApp' });
    const emailToggle = within(dialog).getByRole('checkbox', { name: 'Correo electrónico' });
    expect(whatsappToggle).toBeChecked();
    expect(emailToggle).not.toBeChecked();
    expect(whatsappToggle).toBeDisabled();
    fireEvent.change(within(dialog).getByLabelText('Teléfono 1'), { target: { value: '+56 9 1234 5678' } });
    fireEvent.click(emailToggle);
    expect(within(dialog).getByText('Teléfonos de WhatsApp')).toBeInTheDocument();
    expect(within(dialog).getByText('Correos electrónicos')).toBeInTheDocument();
    expect(within(dialog).getByLabelText('Modalidad de envío')).toHaveValue('simultaneous');
    fireEvent.change(within(dialog).getByLabelText('Correo 1'), { target: { value: 'ops@example.com' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Agregar correo' }));
    fireEvent.change(within(dialog).getByLabelText('Correo 2'), { target: { value: 'team@example.com' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Configurar' }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/panel/api/automation-installations', expect.objectContaining({
      method: 'POST',
      body: JSON.stringify({ recipe_id: adminRecipe.recipe_id, parameters: { channels: ['whatsapp', 'email'], send_modality: 'simultaneous', recipient_whatsapps: ['+56 9 1234 5678'], recipient_emails: ['ops@example.com', 'team@example.com'] } }),
    })));
  });

  it('disabling a channel omits its recipient list and keeps single modality', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      if (String(input).endsWith('/automation-installations') && init?.method === 'POST') return json({ installation: { ...adminInstallation, id: 24 } }, 201);
      const path = String(input);
      return json(path.endsWith('/automation-recipes') ? { recipes: [recipes[0], adminRecipe] } : { installations: [] });
    });
    page(undefined, [recipes[0], adminRecipe]);
    await screen.findByRole('heading', { name: adminRecipe.name });
    fireEvent.click(within(rowFor(adminRecipe.name)).getByRole('button', { name: '+ Configurar' }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.change(within(dialog).getByLabelText('Teléfono 1'), { target: { value: '+56 9 1234 5678' } });
    fireEvent.click(within(dialog).getByRole('checkbox', { name: 'Correo electrónico' }));
    fireEvent.change(within(dialog).getByLabelText('Correo 1'), { target: { value: 'ops@example.com' } });
    fireEvent.click(within(dialog).getByRole('checkbox', { name: 'WhatsApp' }));
    expect(within(dialog).queryByLabelText('Teléfono 1')).not.toBeInTheDocument();
    expect(within(dialog).getByText('Modalidad: canal único (Email).')).toBeInTheDocument();
    expect(within(dialog).getByRole('checkbox', { name: 'Correo electrónico' })).toBeDisabled();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Configurar' }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/panel/api/automation-installations', expect.objectContaining({
      method: 'POST',
      body: JSON.stringify({ recipe_id: adminRecipe.recipe_id, parameters: { channels: ['email'], send_modality: 'single', recipient_emails: ['ops@example.com'] } }),
    })));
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
      body: JSON.stringify({ parameters: { channels: ['whatsapp'], send_modality: 'single', recipient_whatsapps: ['+56912345678'] } }),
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

  it('offers compatible global category inheritance and shows its current recipients', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      if (String(input).endsWith('/automation-installations') && init?.method === 'POST') {
        return json({ installation: { ...adminInstallation, id: 41, parameters: { channel: 'whatsapp', recipient_source: 'global', recipient_category: 'operational' } } }, 201);
      }
      const path = String(input);
      return json(path.endsWith('/automation-recipes') ? { recipes: [recipes[0], adminRecipeWithInheritance] } : { installations: [] });
    });
    const notificationRecipients: NotificationRecipientsResponse = {
      categories: [{
        category: 'operational',
        label: 'Alertas operativas',
        missing: false,
        recipients: [{ id: 7, category: 'operational', name: 'Guardia', channel: 'whatsapp', value: '+56911112222', created_by: 'ana', updated_by: 'ana', created_at: null, updated_at: null }],
      }],
    };
    page(undefined, [recipes[0], adminRecipeWithInheritance], emptyMetaTemplates, undefined, undefined, notificationRecipients);
    await screen.findByRole('heading', { name: adminRecipeWithInheritance.name });
    fireEvent.click(within(rowFor(adminRecipeWithInheritance.name)).getByRole('button', { name: '+ Configurar' }));
    const dialog = await screen.findByRole('dialog');
    const sourceSelect = within(dialog).getByLabelText('Origen de destinatarios');
    expect(sourceSelect).toHaveValue('own');
    expect(within(dialog).getByRole('option', { name: 'Destinatarios propios' })).toBeInTheDocument();
    expect(within(dialog).getByRole('option', { name: 'Categoría global: Alertas operativas' })).toBeInTheDocument();
    fireEvent.change(sourceSelect, { target: { value: 'global:operational' } });
    expect(within(dialog).getByText('+56911112222')).toBeInTheDocument();
    expect(within(dialog).queryByText('Teléfonos de WhatsApp')).not.toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Configurar' }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/panel/api/automation-installations', expect.objectContaining({
      method: 'POST',
      body: JSON.stringify({ recipe_id: adminRecipeWithInheritance.recipe_id, parameters: { channels: ['whatsapp'], send_modality: 'single', recipient_source: 'global', recipient_category: 'operational' } }),
    })));
  });

  it('offers only the channels the catalog reports as available for the recipe', async () => {
    const emailOnlyAdmin: AutomationRecipe = { ...adminRecipe, channel_allowed: ['email'] };
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      if (String(input).endsWith('/automation-installations') && init?.method === 'POST') return json({ installation: { ...adminInstallation, id: 25 } }, 201);
      const path = String(input);
      return json(path.endsWith('/automation-recipes') ? { recipes: [recipes[0], emailOnlyAdmin] } : { installations: [] });
    });
    page(undefined, [recipes[0], emailOnlyAdmin]);
    await screen.findByRole('heading', { name: emailOnlyAdmin.name });
    expect(within(rowFor(emailOnlyAdmin.name)).queryByText('WhatsApp')).not.toBeInTheDocument();
    fireEvent.click(within(rowFor(emailOnlyAdmin.name)).getByRole('button', { name: '+ Configurar' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).queryByRole('checkbox', { name: 'WhatsApp' })).not.toBeInTheDocument();
    expect(within(dialog).getByRole('checkbox', { name: 'Correo electrónico' })).toBeChecked();
    expect(within(dialog).getByRole('checkbox', { name: 'Correo electrónico' })).toBeDisabled();
    expect(within(dialog).getByText('Solo está disponible Email para esta automatización según sus requisitos.')).toBeInTheDocument();
    fireEvent.change(within(dialog).getByLabelText('Correo 1'), { target: { value: 'ops@example.com' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Configurar' }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/panel/api/automation-installations', expect.objectContaining({
      method: 'POST',
      body: JSON.stringify({ recipe_id: emailOnlyAdmin.recipe_id, parameters: { channels: ['email'], send_modality: 'single', recipient_emails: ['ops@example.com'] } }),
    })));
  });

  it('shows the empty inherited category warning in the dialog and the inherited destination in the summary', async () => {
    const inheritedInstallation: AutomationInstallation = {
      id: 42,
      recipe_id: adminRecipeWithInheritance.recipe_id,
      parameters: { channel: 'whatsapp', recipient_source: 'global', recipient_category: 'operational' },
      enabled: true,
      created_by: 'ana',
      created_at: null,
      updated_at: null,
    };
    const notificationRecipients: NotificationRecipientsResponse = {
      categories: [{ category: 'operational', label: 'Alertas operativas', missing: true, recipients: [] }],
    };
    page(async () => ({ installations: [inheritedInstallation] }), [recipes[0], adminRecipeWithInheritance], emptyMetaTemplates, undefined, undefined, notificationRecipients);
    await screen.findByRole('heading', { name: adminRecipeWithInheritance.name });
    const catalogRow = within(rowFor(adminRecipeWithInheritance.name));
    expect(catalogRow.getByText('Categoría global: Alertas operativas')).toBeInTheDocument();
    await waitFor(() => expect(catalogRow.getByText('Sin destinatarios en esta categoría')).toBeInTheDocument());

    fireEvent.click(screen.getByRole('button', { name: /Ver instaladas/ }));
    await waitFor(() => expect(screen.getByRole('tab', { name: 'Instaladas (1)' })).toHaveAttribute('aria-selected', 'true'));
    await screen.findByRole('heading', { name: adminRecipeWithInheritance.name });
    const installedRow = within(rowFor(adminRecipeWithInheritance.name));
    expect(installedRow.getByText('Categoría global: Alertas operativas')).toBeInTheDocument();
    await waitFor(() => expect(installedRow.getByText('Sin destinatarios en esta categoría')).toBeInTheDocument());
    fireEvent.click(installedRow.getByRole('button', { name: 'Editar' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByLabelText('Origen de destinatarios')).toHaveValue('global:operational');
    expect(await within(dialog).findByText(/no tiene destinatarios para WhatsApp/)).toBeInTheDocument();
  });

  it('configures fallback modality with a primary channel, backup list and explicit per-person alternates', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      if (String(input).endsWith('/automation-installations') && init?.method === 'POST') {
        return json({ installation: { ...adminInstallation, id: 44, send_modality: 'fallback', primary_channel: 'email' } }, 201);
      }
      const path = String(input);
      return json(path.endsWith('/automation-recipes') ? { recipes: [recipes[0], adminRecipe] } : { installations: [] });
    });
    page(undefined, [recipes[0], adminRecipe]);
    await screen.findByRole('heading', { name: adminRecipe.name });
    fireEvent.click(within(rowFor(adminRecipe.name)).getByRole('button', { name: '+ Configurar' }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('checkbox', { name: 'Correo electrónico' }));
    fireEvent.change(within(dialog).getByLabelText('Modalidad de envío'), { target: { value: 'fallback' } });
    expect(within(dialog).getByLabelText('Canal principal')).toHaveValue('whatsapp');
    fireEvent.change(within(dialog).getByLabelText('Canal principal'), { target: { value: 'email' } });
    expect(within(dialog).getByText(/El canal WhatsApp se usará como respaldo si Email/)).toBeInTheDocument();
    expect(within(dialog).getByText(/Lista de respaldo de WhatsApp/)).toBeInTheDocument();
    fireEvent.change(within(dialog).getByLabelText('Correo 1'), { target: { value: 'primary@example.com' } });
    fireEvent.change(within(dialog).getByLabelText('Teléfono 1'), { target: { value: '+56 9 8765 4321' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Agregar alternativa' }));
    fireEvent.change(within(dialog).getByLabelText('Contacto principal 1'), { target: { value: 'primary@example.com' } });
    fireEvent.change(within(dialog).getByLabelText('Contacto alternativo 1'), { target: { value: '+56 9 1111 2222' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Configurar' }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/panel/api/automation-installations', expect.objectContaining({ method: 'POST' })));
    const postCall = fetchMock.mock.calls.find(([input, init]) => String(input).endsWith('/automation-installations') && init?.method === 'POST');
    const body = JSON.parse(String(postCall?.[1]?.body)) as { recipe_id: string; parameters: Record<string, unknown> };
    expect(body).toEqual({
      recipe_id: adminRecipe.recipe_id,
      parameters: {
        channels: ['whatsapp', 'email'],
        send_modality: 'fallback',
        primary_channel: 'email',
        recipient_whatsapps: ['+56 9 8765 4321'],
        recipient_emails: ['primary@example.com'],
        recipient_alternates: [{ primary: 'primary@example.com', alternate: '+56 9 1111 2222' }],
      },
    });
  });

  it('offers customer email only as backup for the three allowed recipe kinds and never simultaneously', async () => {
    const backupRecipe: AutomationRecipe = { ...recipes[0], parameters: [...recipes[0].parameters, { key: 'email_backup', label: 'Correo electrónico como respaldo', type: 'email_backup', required: false, default: false }] };
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      if (String(input).endsWith('/automation-installations') && init?.method === 'POST') return json({ installation: { ...installation, id: 45 } }, 201);
      const path = String(input);
      return json(path.endsWith('/automation-recipes') ? { recipes: [backupRecipe, recipes[1]] } : { installations: [] });
    });
    const first = page(undefined, [backupRecipe, recipes[1]]);
    fireEvent.click((await screen.findAllByRole('button', { name: '+ Configurar' }))[0]);
    const backupDialog = await screen.findByRole('dialog');
    expect(within(backupDialog).queryByRole('checkbox', { name: 'WhatsApp' })).not.toBeInTheDocument();
    expect(within(backupDialog).queryByRole('checkbox', { name: 'Correo electrónico' })).not.toBeInTheDocument();
    const backupToggle = within(backupDialog).getByRole('checkbox', { name: 'Correo electrónico como respaldo' });
    expect(backupToggle).not.toBeChecked();
    fireEvent.click(backupToggle);
    fireEvent.click(within(backupDialog).getByRole('button', { name: 'Configurar' }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/panel/api/automation-installations', expect.objectContaining({
      method: 'POST',
      body: JSON.stringify({ recipe_id: backupRecipe.recipe_id, parameters: { channel: 'whatsapp', email_backup: true } }),
    })));
    first.unmount();

    const evaluation = page(undefined, [backupRecipe, recipes[1]]);
    await screen.findByRole('heading', { name: recipes[1].name });
    fireEvent.click(within(rowFor(recipes[1].name)).getByRole('button', { name: '+ Configurar' }));
    const evaluationDialog = await screen.findByRole('dialog');
    expect(within(evaluationDialog).queryByRole('checkbox', { name: 'Correo electrónico como respaldo' })).not.toBeInTheDocument();
    expect(within(evaluationDialog).queryByText(/Correo electrónico como respaldo/)).not.toBeInTheDocument();
    fireEvent.change(within(evaluationDialog).getByLabelText('Días después de la visita'), { target: { value: '3' } });
    fireEvent.click(within(evaluationDialog).getByRole('button', { name: 'Configurar' }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/panel/api/automation-installations', expect.objectContaining({
      method: 'POST',
      body: JSON.stringify({ recipe_id: recipes[1].recipe_id, parameters: { channel: 'whatsapp', days_after: 3 } }),
    })));
    evaluation.unmount();
  });

  it('shows multichannel modality, channels and per-channel destinations in the installed summary', async () => {
    const fallbackInstallation: AutomationInstallation = {
      id: 50,
      recipe_id: adminRecipe.recipe_id,
      parameters: {
        channels: ['whatsapp', 'email'],
        send_modality: 'fallback',
        primary_channel: 'whatsapp',
        recipient_whatsapps: ['+56911112222'],
        recipient_emails: ['backup@example.com'],
      },
      send_modality: 'fallback',
      primary_channel: 'whatsapp',
      enabled: true,
      created_by: 'ana',
      created_at: null,
      updated_at: null,
    };
    page(async () => ({ installations: [fallbackInstallation] }), [recipes[0], adminRecipe]);
    fireEvent.click(screen.getByRole('button', { name: /Ver instaladas/ }));
    await waitFor(() => expect(screen.getByRole('tab', { name: 'Instaladas (1)' })).toHaveAttribute('aria-selected', 'true'));
    await screen.findByRole('heading', { name: adminRecipe.name });
    const installedRow = within(rowFor(adminRecipe.name));
    expect(installedRow.getByText('Modalidad: respaldo · Principal: WhatsApp · Respaldo: Email')).toBeInTheDocument();
    expect(installedRow.getByText(/WhatsApp · Principal/)).toBeInTheDocument();
    expect(installedRow.getByText(/Email · Respaldo/)).toBeInTheDocument();
    expect(installedRow.getByText('+56911112222')).toBeInTheDocument();
    expect(installedRow.getByText('backup@example.com')).toBeInTheDocument();
  });

  it('warns per channel when an inherited multichannel category is empty', async () => {
    const inheritedInstallation: AutomationInstallation = {
      id: 51,
      recipe_id: adminRecipeWithInheritance.recipe_id,
      parameters: {
        channels: ['whatsapp', 'email'],
        send_modality: 'simultaneous',
        recipient_source: 'global',
        recipient_category: 'operational',
      },
      send_modality: 'simultaneous',
      enabled: false,
      created_by: 'ana',
      created_at: null,
      updated_at: null,
    };
    const notificationRecipients: NotificationRecipientsResponse = {
      categories: [{ category: 'operational', label: 'Alertas operativas', missing: true, recipients: [] }],
    };
    page(async () => ({ installations: [inheritedInstallation] }), [recipes[0], adminRecipeWithInheritance], emptyMetaTemplates, undefined, undefined, notificationRecipients);
    fireEvent.click(screen.getByRole('button', { name: /Ver instaladas/ }));
    await waitFor(() => expect(screen.getByRole('tab', { name: 'Instaladas (1)' })).toHaveAttribute('aria-selected', 'true'));
    await screen.findByRole('heading', { name: adminRecipeWithInheritance.name });
    const installedRow = within(rowFor(adminRecipeWithInheritance.name));
    expect(installedRow.getByText('Categoría global: Alertas operativas')).toBeInTheDocument();
    expect(installedRow.getByText('Modalidad: envío simultáneo por WhatsApp y Email')).toBeInTheDocument();
    await waitFor(() => expect(installedRow.getAllByText('Sin destinatarios en esta categoría')).toHaveLength(2));
    expect(installedRow.getByText('La categoría global heredada no tiene destinatarios para este canal. Agrega destinatarios en Configuración → Notificaciones.')).toBeInTheDocument();
  });

  it('renders the backend preview with per-channel destinations and empty warnings', async () => {
    const previewInstallation: AutomationInstallation = {
      id: 60,
      recipe_id: adminRecipe.recipe_id,
      parameters: {
        channels: ['whatsapp', 'email'],
        send_modality: 'fallback',
        primary_channel: 'whatsapp',
        recipient_whatsapps: ['+56911112222'],
        recipient_emails: ['backup@example.com'],
      },
      send_modality: 'fallback',
      primary_channel: 'whatsapp',
      enabled: true,
      created_by: 'ana',
      created_at: null,
      updated_at: null,
    };
    const previewResponse: AutomationPreviewResponse = {
      installation_id: 60,
      recipe_id: adminRecipe.recipe_id,
      trigger_kind: 'event',
      enabled: true,
      send_modality: 'fallback',
      primary_channel: 'whatsapp',
      destinations: [
        { channel: 'whatsapp', role: 'primary', recipients: ['+56911112222'], dynamic: false, empty_reason: null },
        { channel: 'email', role: 'secondary', recipients: [], dynamic: false, empty_reason: 'inherited_category_empty' },
      ],
      generated_at: '2026-12-18T10:00:00Z',
      eligibility_floor: '2026-12-18T10:00:00Z',
      items: [
        { event_type: 'case.created', entity_type: 'case', entity_id: '77', dedupe_key: 'case:77', recipient: '+56911112222', channel: 'whatsapp', customer_id: 1, appointment_id: null, due_at: '2026-12-18T11:00:00Z', outcome: 'enqueue', reason: null },
        { event_type: 'case.created', entity_type: 'case', entity_id: '78', dedupe_key: 'case:78', recipient: null, channel: 'email', customer_id: 2, appointment_id: null, due_at: null, outcome: 'skip', reason: 'missing_recipient' },
      ],
      summary: { total: 2, enqueue: 1, skip: 1 },
    };
    const loadPreview = vi.fn(async () => previewResponse);
    render(<ToastProvider><AutomationRecipesPage
      loadRecipes={async () => ({ recipes: [recipes[0], adminRecipe] })}
      loadInstallations={async () => ({ installations: [previewInstallation] })}
      loadMetaTemplates={loadNoTemplates}
      loadNotificationOperations={async () => ({ operations: [] })}
      loadAutomationPreview={loadPreview}
    /></ToastProvider>);
    fireEvent.click(screen.getByRole('button', { name: /Ver instaladas/ }));
    await waitFor(() => expect(screen.getByRole('tab', { name: 'Instaladas (1)' })).toHaveAttribute('aria-selected', 'true'));
    fireEvent.click(await screen.findByRole('button', { name: 'Vista previa' }));
    const dialog = await screen.findByRole('dialog', { name: /Vista previa de Nueva solicitud al equipo/ });
    await waitFor(() => expect(loadPreview).toHaveBeenCalledWith(60));
    expect(await within(dialog).findByText(/Se realizarían 1 envío y se omitirían 1 envío/)).toBeInTheDocument();
    expect(within(dialog).getByText('Canal principal')).toBeInTheDocument();
    expect(within(dialog).getByText('Canal de respaldo')).toBeInTheDocument();
    expect(within(dialog).getAllByText('+56911112222')).toHaveLength(2);
    expect(within(dialog).getByText(/La categoría global heredada no tiene destinatarios para Email/)).toBeInTheDocument();
    expect(within(dialog).getByText('Se enviaría')).toBeInTheDocument();
    expect(within(dialog).getByText('Se omite')).toBeInTheDocument();
    expect(within(dialog).getByText('Sin destinatario')).toBeInTheDocument();
    expect(within(dialog).getByText('Sin destinatario configurado')).toBeInTheDocument();
  });

  it('shows the honest empty state in the preview when there are no pending sends', async () => {
    const previewInstallation: AutomationInstallation = { ...installation, id: 61 };
    render(<ToastProvider><AutomationRecipesPage
      loadRecipes={async () => ({ recipes })}
      loadInstallations={async () => ({ installations: [previewInstallation] })}
      loadMetaTemplates={loadNoTemplates}
      loadNotificationOperations={async () => ({ operations: [] })}
      loadAutomationPreview={async () => ({
        installation_id: 61,
        recipe_id: recipes[0].recipe_id,
        trigger_kind: 'event',
        enabled: false,
        destinations: [{ channel: 'whatsapp', role: 'channel', recipients: [], dynamic: true, empty_reason: null }],
        generated_at: '2026-12-18T10:00:00Z',
        eligibility_floor: '2026-12-18T10:00:00Z',
        items: [],
        summary: { total: 0, enqueue: 0, skip: 0 },
      })}
    /></ToastProvider>);
    fireEvent.click(screen.getByRole('button', { name: /Ver instaladas/ }));
    await waitFor(() => expect(screen.getByRole('tab', { name: 'Instaladas (1)' })).toHaveAttribute('aria-selected', 'true'));
    fireEvent.click(await screen.findByRole('button', { name: 'Vista previa' }));
    const dialog = await screen.findByRole('dialog', { name: /Vista previa de Confirmación de reserva/ });
    expect(await within(dialog).findByText('No hay envíos pendientes para este momento')).toBeInTheDocument();
    expect(within(dialog).getByText(/Esta automatización responde a eventos/)).toBeInTheDocument();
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

const notificationAttempt = (overrides: Partial<NotificationOperationAttempt> = {}): NotificationOperationAttempt => ({
  attempt_number: 1,
  status: 'sent',
  error: null,
  external_id: 'wamid.ABC123',
  provider_status: 'delivered',
  provider_error: null,
  provider_status_at: '2026-12-18T10:00:05Z',
  created_at: '2026-12-18T10:00:00Z',
  ...overrides,
});

const notificationOperation = (overrides: Partial<NotificationOperation> = {}): NotificationOperation => ({
  id: 1,
  recipient: '+56912345678',
  channel: 'whatsapp',
  source_entity: 'test',
  source_id: 'test',
  status: 'sent',
  attempts: 1,
  error: null,
  next_attempt_at: '2026-12-18T10:00:00Z',
  last_attempt_at: '2026-12-18T10:00:00Z',
  delivered_at: '2026-12-18T10:00:05Z',
  provider_status: 'delivered',
  provider_error: null,
  action: null,
  created_at: '2026-12-18T10:00:00Z',
  content: 'Prueba de notificación',
  max_attempts: 3,
  provider_status_at: '2026-12-18T10:00:05Z',
  attempts_log: [notificationAttempt()],
  ...overrides,
});

const sentOperation = notificationOperation();
const retryableOperation = notificationOperation({
  id: 2,
  recipient: 'ops@example.com',
  channel: 'email',
  source_entity: 'appointment',
  source_id: '77',
  status: 'retryable',
  attempts: 2,
  error: 'timeout',
  provider_status: 'failed',
  provider_error: 'Meta rechazó el mensaje',
  action: 'retry',
  attempts_log: [
    notificationAttempt({ status: 'failed', external_id: null, provider_status: 'failed', provider_error: 'Meta rechazó el mensaje', error: 'timeout' }),
    notificationAttempt({ attempt_number: 2, status: 'failed', external_id: null, provider_status: null, provider_error: null, error: 'timeout' }),
  ],
});
const permanentlyFailedOperation = notificationOperation({
  id: 3,
  recipient: 'admin@lumat.cl',
  channel: 'panel',
  source_entity: 'panel',
  source_id: '5',
  status: 'permanently_failed',
  attempts: 3,
  error: 'no destination',
  delivered_at: null,
  provider_status: null,
  provider_error: null,
  provider_status_at: null,
  action: null,
  attempts_log: [],
});
const pendingOperation = notificationOperation({
  id: 4,
  recipient: '+56987654321',
  channel: 'push',
  source_entity: 'notification_failure',
  source_id: '9',
  status: 'pending',
  attempts: 0,
  error: null,
  delivered_at: null,
  provider_status: null,
  provider_error: null,
  provider_status_at: null,
  action: null,
  attempts_log: [],
});
const sendingOperation = notificationOperation({
  id: 5,
  recipient: '+56911112222',
  channel: 'whatsapp',
  source_entity: 'case',
  source_id: '12',
  status: 'sending',
  attempts: 1,
  delivered_at: null,
  provider_status: 'sent',
  provider_error: null,
  action: null,
  attempts_log: [notificationAttempt({ status: 'sending', external_id: null, provider_status: null })],
});
const cancelledOperation = notificationOperation({
  id: 6,
  recipient: '+56900000000',
  channel: 'whatsapp',
  source_entity: 'visit_actions',
  source_id: '3',
  status: 'cancelled',
  attempts: 0,
  error: null,
  delivered_at: null,
  provider_status: null,
  provider_error: null,
  provider_status_at: null,
  action: null,
  attempts_log: [],
});

const defaultAuthorizedRecipients: AuthorizedTestRecipient[] = [
  { name: 'Guardia', channel: 'whatsapp', recipient: '+56912345678' },
  { name: 'Operaciones', channel: 'email', recipient: 'ops@example.com' },
];

interface RenderOperationsOptions {
  loadAuthorizedRecipients?: () => Promise<AuthorizedRecipientsResponse>;
  saveAuthorizedRecipients?: (recipients: AuthorizedTestRecipient[]) => Promise<AuthorizedRecipientsResponse>;
}

const renderOperations = (loadOperations: () => Promise<NotificationOperationsResponse>, options: RenderOperationsOptions = {}) => render(<ToastProvider><AutomationRecipesPage
  initialTab="operations"
  loadRecipes={async () => ({ recipes })}
  loadInstallations={async () => ({ installations: [] })}
  loadMetaTemplates={loadNoTemplates}
  loadNotificationOperations={loadOperations}
  loadAuthorizedRecipients={options.loadAuthorizedRecipients ?? (async () => ({ recipients: defaultAuthorizedRecipients }))}
  saveAuthorizedRecipients={options.saveAuthorizedRecipients ?? (async (recipients) => ({ recipients }))}
/></ToastProvider>);

const operationsTable = (): HTMLElement => {
  const table = document.querySelector('.automation-recipes__operations-table');
  if (!table) throw new Error('No encontramos la tabla de envíos');
  return table as HTMLElement;
};

const operationsRow = (recipient: string, scope: ParentNode = operationsTable()): HTMLElement => {
  const row = Array.from(scope.querySelectorAll('tbody tr')).find((candidate) => candidate.textContent?.includes(recipient));
  if (!row) throw new Error(`No encontramos la fila de ${recipient}`);
  return row as HTMLElement;
};

describe('AutomationRecipesPage — Envíos', () => {
  afterEach(() => vi.restoreAllMocks());

  it('renders the Envíos tab with translated states, channels, origins, provider detail and attempts', async () => {
    renderOperations(async () => ({ operations: [sentOperation, retryableOperation, permanentlyFailedOperation, pendingOperation, sendingOperation, cancelledOperation] }));
    expect(await screen.findByRole('tab', { name: 'Envíos' })).toHaveAttribute('aria-selected', 'true');
    await waitFor(() => expect(operationsTable()).toBeInTheDocument());
    const table = operationsTable();

    const sent = operationsRow('+56912345678', table);
    expect(within(sent).getByText('Prueba')).toBeInTheDocument();
    expect(within(sent).getByText('WhatsApp')).toBeInTheDocument();
    expect(within(sent).getByText('Enviada')).toBeInTheDocument();
    expect(within(sent).getByText('Entregado')).toBeInTheDocument();
    expect(within(sent).getByText('1/3')).toBeInTheDocument();
    expect(sent.querySelector('time')).toHaveAttribute('datetime', '2026-12-18T10:00:00Z');

    const retryable = operationsRow('ops@example.com', table);
    expect(within(retryable).getByText('Email')).toBeInTheDocument();
    expect(within(retryable).getByText('appointment')).toBeInTheDocument();
    expect(within(retryable).getByText('Reintentable')).toBeInTheDocument();
    expect(within(retryable).getByText('Fallido')).toBeInTheDocument();
    expect(within(retryable).getByText('Meta rechazó el mensaje')).toBeInTheDocument();
    expect(within(retryable).getByText('2/3')).toBeInTheDocument();

    const permanentlyFailed = operationsRow('admin@lumat.cl', table);
    expect(within(permanentlyFailed).getByText('Panel')).toBeInTheDocument();
    expect(within(permanentlyFailed).getByText('Fallida definitivamente')).toBeInTheDocument();
    expect(within(permanentlyFailed).getByText('3/3')).toBeInTheDocument();
    expect(within(permanentlyFailed).getByText('—')).toBeInTheDocument();

    const pending = operationsRow('+56987654321', table);
    expect(within(pending).getByText('Push')).toBeInTheDocument();
    expect(within(pending).getByText('notification_failure')).toBeInTheDocument();
    expect(within(pending).getByText('Pendiente')).toBeInTheDocument();
    expect(within(pending).getByText('0/3')).toBeInTheDocument();

    const sending = operationsRow('+56911112222', table);
    expect(within(sending).getByText('Enviando')).toBeInTheDocument();
    expect(within(sending).getByText('Enviado')).toBeInTheDocument();
    expect(within(sending).getByText('case')).toBeInTheDocument();

    const cancelled = operationsRow('+56900000000', table);
    expect(within(cancelled).getByText('Cancelada')).toBeInTheDocument();
    expect(within(cancelled).getByText('visit_actions')).toBeInTheDocument();

    const cards = document.querySelector('.automation-recipes__operation-cards');
    expect(cards?.querySelectorAll('.automation-recipes__operation-card')).toHaveLength(6);
    const retryableCard = Array.from(cards?.querySelectorAll('.automation-recipes__operation-card') ?? []).find((card) => card.textContent?.includes('ops@example.com'));
    expect(retryableCard).toBeTruthy();
    expect(within(retryableCard as HTMLElement).getByText('Meta rechazó el mensaje')).toBeInTheDocument();
    expect(within(retryableCard as HTMLElement).getByText('2/3')).toBeInTheDocument();
    expect(within(retryableCard as HTMLElement).getByText('Reintentable')).toBeInTheDocument();
    expect(within(retryableCard as HTMLElement).getByText('Ver intentos')).toBeInTheDocument();
  });

  it('types notification operation channel and status with the declared unions', () => {
    const status: NotificationOperationStatus = sentOperation.status;
    const channel: NotificationOperationChannel = sentOperation.channel;
    expect(status).toBe('sent');
    expect(channel).toBe('whatsapp');
  });

  it('uses action, not status, to decide Reintentar when the two disagree', async () => {
    const statusRetryableBlocked = notificationOperation({
      id: 21,
      recipient: 'retryable-sin-action@example.com',
      status: 'retryable',
      action: null,
      attempts_log: [],
    });
    const statusFailedBlocked = notificationOperation({
      id: 22,
      recipient: 'failed-sin-action@example.com',
      status: 'failed',
      action: null,
      attempts_log: [],
    });
    const actionRetryAllowed = notificationOperation({
      id: 23,
      recipient: 'action-retry@example.com',
      status: 'sent',
      action: 'retry',
      attempts_log: [],
    });
    renderOperations(async () => ({ operations: [statusRetryableBlocked, statusFailedBlocked, actionRetryAllowed] }));
    await waitFor(() => expect(operationsTable()).toBeInTheDocument());

    expect(within(operationsRow('retryable-sin-action@example.com')).queryByRole('button', { name: 'Reintentar' })).not.toBeInTheDocument();
    expect(within(operationsRow('failed-sin-action@example.com')).queryByRole('button', { name: 'Reintentar' })).not.toBeInTheDocument();
    expect(within(operationsRow('action-retry@example.com')).getByRole('button', { name: 'Reintentar' })).toBeEnabled();
  });

  it('offers Reintentar only for retryable and failed operations, disables it in flight, calls the retry endpoint and refreshes', async () => {
    const failedOperation = notificationOperation({
      id: 8,
      recipient: 'fallo@example.com',
      channel: 'email',
      source_entity: 'appointment',
      status: 'failed',
      attempts: 1,
      error: 'smtp down',
      provider_status: null,
      provider_error: null,
      action: 'retry',
      attempts_log: [],
    });
    let finishRetry!: (response: Response) => void;
    const pendingRetry = new Promise<Response>((resolve) => { finishRetry = resolve; });
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      if (String(input) === '/panel/api/notification-operations/2/retry' && init?.method === 'POST') return pendingRetry;
      throw new Error(`unexpected fetch ${String(input)}`);
    });
    let loads = 0;
    const loadOperations = vi.fn(async (): Promise<NotificationOperationsResponse> => {
      loads += 1;
      return {
        operations: loads === 1
          ? [retryableOperation, failedOperation, sentOperation, permanentlyFailedOperation]
          : [{ ...retryableOperation, status: 'pending', error: null, action: null }, failedOperation, sentOperation, permanentlyFailedOperation],
      };
    });
    renderOperations(loadOperations);
    await waitFor(() => expect(operationsTable()).toBeInTheDocument());

    expect(within(operationsRow('+56912345678')).queryByRole('button', { name: 'Reintentar' })).not.toBeInTheDocument();
    expect(within(operationsRow('admin@lumat.cl')).queryByRole('button', { name: 'Reintentar' })).not.toBeInTheDocument();
    expect(within(operationsRow('fallo@example.com')).getByRole('button', { name: 'Reintentar' })).toBeEnabled();

    fireEvent.click(within(operationsRow('ops@example.com')).getByRole('button', { name: 'Reintentar' }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/panel/api/notification-operations/2/retry', expect.objectContaining({ method: 'POST' })));
    const busy = within(operationsRow('ops@example.com')).getByRole('button', { name: 'Reintentando…' });
    expect(busy).toBeDisabled();

    finishRetry(json({ ok: true, operation: { ...retryableOperation, status: 'pending', action: null } }));
    expect(await screen.findByText('Reintento solicitado.', { selector: '.toast__message' })).toBeInTheDocument();
    await waitFor(() => expect(loadOperations).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(within(operationsRow('ops@example.com')).getByText('Pendiente')).toBeInTheDocument());
    expect(within(operationsRow('ops@example.com')).queryByRole('button', { name: 'Reintentar' })).not.toBeInTheDocument();
  });

  it('shows the honest backend detail when a retry is rejected and re-enables Reintentar', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      if (String(input).endsWith('/retry')) return json({ detail: { code: 'notification_not_retryable', message: 'notification is not retryable' } }, 409);
      throw new Error(`unexpected fetch ${String(input)}`);
    });
    renderOperations(async () => ({ operations: [retryableOperation] }));
    await waitFor(() => expect(operationsTable()).toBeInTheDocument());
    fireEvent.click(within(operationsRow('ops@example.com')).getByRole('button', { name: 'Reintentar' }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/panel/api/notification-operations/2/retry', expect.objectContaining({ method: 'POST' })));
    expect(await within(operationsRow('ops@example.com')).findByRole('alert')).toHaveTextContent('notification is not retryable');
    expect(within(operationsRow('ops@example.com')).getByRole('button', { name: 'Reintentar' })).toBeEnabled();
  });

  it('shows the attempt log in a dialog with attempt status, errors, provider detail and external id', async () => {
    const operation = notificationOperation({
      id: 7,
      recipient: 'intentos@example.com',
      channel: 'email',
      source_entity: 'appointment',
      status: 'retryable',
      attempts: 2,
      error: 'timeout',
      action: 'retry',
      provider_status: 'failed',
      provider_error: 'Meta rechazó el mensaje',
      attempts_log: [
        notificationAttempt({ attempt_number: 1, status: 'failed', error: 'timeout', external_id: 'wamid.1', provider_status: 'failed', provider_error: 'Meta rechazó el mensaje' }),
        notificationAttempt({ attempt_number: 2, status: 'failed', error: 'timeout', external_id: null, provider_status: null, provider_error: null }),
      ],
    });
    renderOperations(async () => ({ operations: [operation] }));
    await waitFor(() => expect(operationsTable()).toBeInTheDocument());
    fireEvent.click(within(operationsRow('intentos@example.com')).getByRole('button', { name: 'Ver intentos' }));
    const dialog = await screen.findByRole('dialog', { name: 'Intentos de envío' });
    expect(within(dialog).getByText('Intento 1')).toBeInTheDocument();
    expect(within(dialog).getByText('Intento 2')).toBeInTheDocument();
    expect(within(dialog).getByText('wamid.1')).toBeInTheDocument();
    expect(within(dialog).getAllByText('timeout')).toHaveLength(2);
    expect(within(dialog).getByText('Meta rechazó el mensaje')).toBeInTheDocument();
    expect(within(dialog).getAllByText('Fallido')).toHaveLength(3);
  });

  it('opens the test-send dialog, filters authorized recipients by channel, sends the payload and refreshes the history', async () => {
    const created = notificationOperation({ id: 99, recipient: 'ops@example.com', channel: 'email', source_entity: 'test', status: 'sent', provider_status: 'delivered', attempts: 1 });
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      if (String(input) === '/panel/api/notification-operations/test' && init?.method === 'POST') return json({ ok: true, operation: created });
      throw new Error(`unexpected fetch ${String(input)}`);
    });
    let loads = 0;
    const loadOperations = vi.fn(async (): Promise<NotificationOperationsResponse> => {
      loads += 1;
      return { operations: loads === 1 ? [] : [created, sentOperation] };
    });
    renderOperations(loadOperations);
    expect(await screen.findByText('Aún no hay envíos registrados')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Actualizar' })).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Enviar prueba' }));
    const dialog = await screen.findByRole('dialog', { name: 'Envío de prueba' });
    const channel = within(dialog).getByLabelText('Canal');
    expect(channel).toHaveValue('whatsapp');
    expect(within(dialog).queryByLabelText('Número de WhatsApp')).not.toBeInTheDocument();
    expect(within(dialog).queryByLabelText('Correo electrónico')).not.toBeInTheDocument();
    const whatsappRecipient = await within(dialog).findByLabelText('Destinatario');
    expect(within(whatsappRecipient).getByRole('option', { name: 'Guardia — +56912345678' })).toBeInTheDocument();
    expect(within(whatsappRecipient).queryByRole('option', { name: /Operaciones/ })).not.toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: 'Enviar prueba' })).toBeDisabled();

    fireEvent.change(channel, { target: { value: 'email' } });
    const emailRecipient = within(dialog).getByLabelText('Destinatario');
    expect(within(emailRecipient).getByRole('option', { name: 'Operaciones — ops@example.com' })).toBeInTheDocument();
    expect(within(emailRecipient).queryByRole('option', { name: /Guardia/ })).not.toBeInTheDocument();
    expect(within(dialog).getByText('0/1000')).toBeInTheDocument();

    fireEvent.change(emailRecipient, { target: { value: 'ops@example.com' } });
    fireEvent.change(within(dialog).getByLabelText('Mensaje'), { target: { value: 'Hola desde el panel' } });
    expect(within(dialog).getByText('19/1000')).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Enviar prueba' }));

    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/panel/api/notification-operations/test', expect.objectContaining({
      method: 'POST',
      body: JSON.stringify({ channel: 'email', recipient: 'ops@example.com', message: 'Hola desde el panel' }),
    })));
    expect(await screen.findByText('Envío de prueba enviado.', { selector: '.toast__message' })).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    await waitFor(() => expect(loadOperations).toHaveBeenCalledTimes(2));
    expect(await within(operationsRow('ops@example.com')).findByText('Enviada')).toBeInTheDocument();
  });

  it('keeps Enviar prueba disabled without an authorized recipient and for an empty or whitespace-only message', async () => {
    renderOperations(async () => ({ operations: [] }));
    fireEvent.click(await screen.findByRole('button', { name: 'Enviar prueba' }));
    const dialog = await screen.findByRole('dialog', { name: 'Envío de prueba' });
    const submit = within(dialog).getByRole('button', { name: 'Enviar prueba' });
    expect(submit).toBeDisabled();
    fireEvent.change(await within(dialog).findByLabelText('Destinatario'), { target: { value: '+56912345678' } });
    expect(submit).toBeDisabled();
    fireEvent.change(within(dialog).getByLabelText('Mensaje'), { target: { value: '   ' } });
    expect(submit).toBeDisabled();
    fireEvent.change(within(dialog).getByLabelText('Mensaje'), { target: { value: 'Mensaje válido' } });
    expect(submit).toBeEnabled();
  });

  it('surfaces the real operation error when the test send is not delivered and refreshes the history', async () => {
    const failed = notificationOperation({
      id: 98,
      recipient: '+56912345678',
      channel: 'whatsapp',
      source_entity: 'test',
      status: 'retryable',
      attempts: 1,
      error: 'whatsapp 24h window closed',
      provider_status: 'failed',
      provider_error: 'Meta rechazó el mensaje',
      action: 'retry',
    });
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      if (String(input) === '/panel/api/notification-operations/test' && init?.method === 'POST') return json({ ok: true, operation: failed });
      throw new Error(`unexpected fetch ${String(input)}`);
    });
    let loads = 0;
    const loadOperations = vi.fn(async (): Promise<NotificationOperationsResponse> => {
      loads += 1;
      return { operations: loads === 1 ? [] : [failed] };
    });
    renderOperations(loadOperations);
    fireEvent.click(await screen.findByRole('button', { name: 'Enviar prueba' }));
    const dialog = await screen.findByRole('dialog', { name: 'Envío de prueba' });
    fireEvent.change(await within(dialog).findByLabelText('Destinatario'), { target: { value: '+56912345678' } });
    fireEvent.change(within(dialog).getByLabelText('Mensaje'), { target: { value: 'Hola' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Enviar prueba' }));

    const toast = await screen.findByText(/whatsapp 24h window closed/, { selector: '.toast__message' });
    expect(toast).toHaveTextContent('Reintentable');
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    await waitFor(() => expect(loadOperations).toHaveBeenCalledTimes(2));
    expect(await within(operationsRow('+56912345678')).findByText('Reintentable')).toBeInTheDocument();
  });

  it('keeps the send dialog open with the backend detail on a validation error and enters denied on 403', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      if (String(input) === '/panel/api/notification-operations/test') return json({ detail: 'recipient is not authorized' }, 422);
      throw new Error(`unexpected fetch ${String(input)}`);
    });
    const first = renderOperations(async () => ({ operations: [] }));
    fireEvent.click(await screen.findByRole('button', { name: 'Enviar prueba' }));
    const dialog = await screen.findByRole('dialog', { name: 'Envío de prueba' });
    fireEvent.change(await within(dialog).findByLabelText('Destinatario'), { target: { value: '+56912345678' } });
    fireEvent.change(within(dialog).getByLabelText('Mensaje'), { target: { value: 'Hola' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Enviar prueba' }));
    expect(await within(dialog).findByText('recipient is not authorized')).toBeInTheDocument();
    expect(screen.getByRole('dialog', { name: 'Envío de prueba' })).toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: 'Enviar prueba' })).toBeEnabled();
    first.unmount();

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      if (String(input) === '/panel/api/notification-operations/test') return json({ detail: 'admin role required' }, 403);
      throw new Error(`unexpected fetch ${String(input)}`);
    });
    renderOperations(async () => ({ operations: [] }));
    fireEvent.click(await screen.findByRole('button', { name: 'Enviar prueba' }));
    const second = await screen.findByRole('dialog', { name: 'Envío de prueba' });
    fireEvent.change(await within(second).findByLabelText('Destinatario'), { target: { value: '+56912345678' } });
    fireEvent.change(within(second).getByLabelText('Mensaje'), { target: { value: 'Hola' } });
    fireEvent.click(within(second).getByRole('button', { name: 'Enviar prueba' }));
    expect(await screen.findByText('No tienes permiso para ver los envíos')).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Enviar prueba' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Actualizar' })).not.toBeInTheDocument();
  });

  it('renders loading, error with reload, denied and Actualizar refresh states for the Envíos tab', async () => {
    let resolveOps!: (value: NotificationOperationsResponse) => void;
    const loading = renderOperations(() => new Promise((resolve) => { resolveOps = resolve; }));
    expect(await screen.findByRole('status', { name: 'Cargando los envíos' })).toBeInTheDocument();
    resolveOps({ operations: [sentOperation] });
    await waitFor(() => expect(operationsTable()).toBeInTheDocument());
    loading.unmount();

    let attempts = 0;
    const errorRender = renderOperations(async () => {
      attempts += 1;
      if (attempts === 1) throw new Error('network');
      return { operations: [sentOperation] };
    });
    expect(await screen.findByText('No pudimos cargar los envíos')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Reintentar' }));
    await waitFor(() => expect(attempts).toBe(2));
    await waitFor(() => expect(within(operationsRow('+56912345678')).getByText('Enviada')).toBeInTheDocument());
    errorRender.unmount();

    const denied = renderOperations(async () => { throw new ApiError(403, 'Forbidden'); });
    expect(await screen.findByText('No tienes permiso para ver los envíos')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Actualizar' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Enviar prueba' })).not.toBeInTheDocument();
    denied.unmount();

    const loadOperations = vi.fn(async (): Promise<NotificationOperationsResponse> => ({ operations: [sentOperation] }));
    renderOperations(loadOperations);
    await waitFor(() => expect(operationsTable()).toBeInTheDocument());
    expect(loadOperations).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: 'Actualizar' }));
    await waitFor(() => expect(loadOperations).toHaveBeenCalledTimes(2));
  });

  it('keeps the Envíos table visible without a skeleton while Actualizar is in flight and updates the data when it resolves', async () => {
    let finishRefresh!: (value: NotificationOperationsResponse) => void;
    const refreshed = notificationOperation({
      id: 50,
      recipient: 'actualizado@example.com',
      channel: 'email',
      status: 'sent',
      attempts: 1,
    });
    let loads = 0;
    const loadOperations = vi.fn(async (): Promise<NotificationOperationsResponse> => {
      loads += 1;
      if (loads === 1) return { operations: [sentOperation] };
      return new Promise<NotificationOperationsResponse>((resolve) => { finishRefresh = resolve; });
    });
    renderOperations(loadOperations);
    await waitFor(() => expect(operationsTable()).toBeInTheDocument());
    expect(within(operationsRow('+56912345678')).getByText('Enviada')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Actualizar' }));
    await waitFor(() => expect(loadOperations).toHaveBeenCalledTimes(2));
    expect(screen.queryByRole('status', { name: 'Cargando los envíos' })).not.toBeInTheDocument();
    expect(operationsTable()).toBeInTheDocument();
    expect(within(operationsRow('+56912345678')).getByText('Enviada')).toBeInTheDocument();

    finishRefresh({ operations: [refreshed] });
    await waitFor(() => expect(within(operationsTable()).queryByText('+56912345678')).not.toBeInTheDocument());
    expect(within(operationsRow('actualizado@example.com')).getByText('Enviada')).toBeInTheDocument();
  });

  it('manages authorized recipients with add, edit, remove, save and keeps the send dropdown in sync', async () => {
    const initial: AuthorizedTestRecipient[] = [
      { name: 'Guardia', channel: 'whatsapp', recipient: '+56912345678' },
      { name: 'Operaciones', channel: 'email', recipient: 'ops@example.com' },
    ];
    let saved: AuthorizedTestRecipient[] | null = null;
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      if (String(input) === '/panel/api/notification-operations/authorized-recipients') {
        if (init?.method === 'PUT') {
          saved = (JSON.parse(String(init.body)) as { recipients: AuthorizedTestRecipient[] }).recipients;
          return json({ recipients: saved });
        }
        return json({ recipients: saved ?? initial });
      }
      throw new Error(`unexpected fetch ${String(input)}`);
    });
    render(<ToastProvider><AutomationRecipesPage
      initialTab="operations"
      loadRecipes={async () => ({ recipes })}
      loadInstallations={async () => ({ installations: [] })}
      loadMetaTemplates={loadNoTemplates}
      loadNotificationOperations={async () => ({ operations: [sentOperation] })}
    /></ToastProvider>);
    await waitFor(() => expect(operationsTable()).toBeInTheDocument());

    fireEvent.click(screen.getByRole('button', { name: /Destinatarios autorizados/ }));
    const dialog = await screen.findByRole('dialog', { name: 'Destinatarios autorizados' });
    expect(await within(dialog).findByLabelText('Nombre 1')).toHaveValue('Guardia');
    expect(within(dialog).getByLabelText('Canal 2')).toHaveValue('email');
    expect(within(dialog).getByLabelText('Correo electrónico 2')).toHaveValue('ops@example.com');

    fireEvent.change(within(dialog).getByLabelText('Nombre 1'), { target: { value: 'Guardia nocturna' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Quitar destinatario 2' }));
    expect(within(dialog).queryByLabelText('Nombre 2')).not.toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: /Agregar destinatario/ }));
    fireEvent.change(within(dialog).getByLabelText('Nombre 2'), { target: { value: 'Respaldos' } });
    fireEvent.change(within(dialog).getByLabelText('Canal 2'), { target: { value: 'email' } });
    fireEvent.change(within(dialog).getByLabelText('Correo electrónico 2'), { target: { value: 'respaldo@example.com' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Guardar cambios' }));

    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/panel/api/notification-operations/authorized-recipients', expect.objectContaining({
      method: 'PUT',
      body: JSON.stringify({ recipients: [
        { name: 'Guardia nocturna', channel: 'whatsapp', recipient: '+56912345678' },
        { name: 'Respaldos', channel: 'email', recipient: 'respaldo@example.com' },
      ] }),
    })));
    expect(await screen.findByText('Destinatarios autorizados guardados.', { selector: '.toast__message' })).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());

    fireEvent.click(screen.getByRole('button', { name: 'Enviar prueba' }));
    const sendDialog = await screen.findByRole('dialog', { name: 'Envío de prueba' });
    const whatsapp = await within(sendDialog).findByLabelText('Destinatario');
    expect(within(whatsapp).getByRole('option', { name: 'Guardia nocturna — +56912345678' })).toBeInTheDocument();
    expect(within(whatsapp).queryByRole('option', { name: /Operaciones/ })).not.toBeInTheDocument();
    fireEvent.change(within(sendDialog).getByLabelText('Canal'), { target: { value: 'email' } });
    const email = within(sendDialog).getByLabelText('Destinatario');
    expect(within(email).getByRole('option', { name: 'Respaldos — respaldo@example.com' })).toBeInTheDocument();
  });

  it('does not keep a stale authorized override after saving and reloading from the server', async () => {
    let server: AuthorizedTestRecipient[] = [
      { name: 'Guardia', channel: 'whatsapp', recipient: '+56912345678' },
    ];
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      if (String(input) === '/panel/api/notification-operations/authorized-recipients') {
        if (init?.method === 'PUT') {
          server = (JSON.parse(String(init.body)) as { recipients: AuthorizedTestRecipient[] }).recipients;
          return json({ recipients: server });
        }
        return json({ recipients: server });
      }
      throw new Error(`unexpected fetch ${String(input)}`);
    });
    render(<ToastProvider><AutomationRecipesPage
      initialTab="operations"
      loadRecipes={async () => ({ recipes })}
      loadInstallations={async () => ({ installations: [] })}
      loadMetaTemplates={loadNoTemplates}
      loadNotificationOperations={async () => ({ operations: [sentOperation] })}
    /></ToastProvider>);
    const user = userEvent.setup();
    await waitFor(() => expect(operationsTable()).toBeInTheDocument());

    fireEvent.click(screen.getByRole('button', { name: /Destinatarios autorizados/ }));
    const dialog = await screen.findByRole('dialog', { name: 'Destinatarios autorizados' });
    fireEvent.change(await within(dialog).findByLabelText('Nombre 1'), { target: { value: 'Guardia editada' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Guardar cambios' }));
    expect(await screen.findByText('Destinatarios autorizados guardados.', { selector: '.toast__message' })).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());

    server = [{ name: 'Externo', channel: 'whatsapp', recipient: '+56977770000' }];
    await user.click(screen.getByRole('tab', { name: /Catálogo/ }));
    await waitFor(() => expect(screen.getByRole('tab', { name: /Catálogo/ })).toHaveAttribute('aria-selected', 'true'));
    await user.click(screen.getByRole('tab', { name: 'Envíos' }));
    await waitFor(() => expect(screen.getByRole('tab', { name: 'Envíos' })).toHaveAttribute('aria-selected', 'true'));
    await waitFor(() => {
      const reads = fetchMock.mock.calls.filter(([input, init]) => String(input) === '/panel/api/notification-operations/authorized-recipients' && init?.method !== 'PUT');
      expect(reads.length).toBeGreaterThanOrEqual(2);
    });

    fireEvent.click(await screen.findByRole('button', { name: 'Enviar prueba' }));
    const sendDialog = await screen.findByRole('dialog', { name: 'Envío de prueba' });
    const select = await within(sendDialog).findByLabelText('Destinatario');
    expect(within(select).getByRole('option', { name: 'Externo — +56977770000' })).toBeInTheDocument();
    expect(within(select).queryByRole('option', { name: /Guardia editada/ })).not.toBeInTheDocument();
  });

  it('blocks test sends when the authorized list is empty and opens management from the empty states', async () => {
    const loadAuthorized = vi.fn(async (): Promise<AuthorizedRecipientsResponse> => ({ recipients: [] }));
    renderOperations(async () => ({ operations: [sentOperation] }), { loadAuthorizedRecipients: loadAuthorized });
    expect(await screen.findByText('Los envíos de prueba están bloqueados')).toBeInTheDocument();
    expect(screen.getByText(/No hay destinatarios autorizados configurados/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Configurar destinatarios autorizados' })).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Enviar prueba' }));
    const sendDialog = await screen.findByRole('dialog', { name: 'Envío de prueba' });
    expect(await within(sendDialog).findByText('No hay destinatarios autorizados configurados')).toBeInTheDocument();
    expect(within(sendDialog).queryByLabelText('Destinatario')).not.toBeInTheDocument();
    expect(within(sendDialog).queryByLabelText('Número de WhatsApp')).not.toBeInTheDocument();
    expect(within(sendDialog).queryByLabelText('Mensaje')).not.toBeInTheDocument();
    expect(within(sendDialog).getByRole('button', { name: 'Enviar prueba' })).toBeDisabled();

    fireEvent.click(within(sendDialog).getByRole('button', { name: 'Configurar destinatarios autorizados' }));
    const management = await screen.findByRole('dialog', { name: 'Destinatarios autorizados' });
    expect(screen.queryByRole('dialog', { name: 'Envío de prueba' })).not.toBeInTheDocument();
    expect(await within(management).findByText('No hay destinatarios autorizados')).toBeInTheDocument();
    expect(within(management).getByRole('button', { name: /Agregar destinatario/ })).toBeInTheDocument();
  });

  it('shows an honest filtered-empty recipient state when the channel has no authorized recipients', async () => {
    const onlyWhatsapp: AuthorizedTestRecipient[] = [{ name: 'Guardia', channel: 'whatsapp', recipient: '+56912345678' }];
    renderOperations(async () => ({ operations: [sentOperation] }), {
      loadAuthorizedRecipients: async () => ({ recipients: onlyWhatsapp }),
    });
    await waitFor(() => expect(operationsTable()).toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: 'Enviar prueba' }));
    const dialog = await screen.findByRole('dialog', { name: 'Envío de prueba' });
    expect(await within(dialog).findByLabelText('Destinatario')).toBeInTheDocument();
    fireEvent.change(within(dialog).getByLabelText('Canal'), { target: { value: 'email' } });
    expect(within(dialog).queryByLabelText('Destinatario')).not.toBeInTheDocument();
    expect(within(dialog).getByText('No hay destinatarios autorizados para Email')).toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: 'Configurar destinatarios autorizados' })).toBeInTheDocument();
    fireEvent.change(within(dialog).getByLabelText('Canal'), { target: { value: 'whatsapp' } });
    expect(within(dialog).getByLabelText('Destinatario')).toBeInTheDocument();
  });

  it('shows loading and retryable error states for authorized recipients and keeps save errors inline', async () => {
    let resolveAuthorized!: (value: AuthorizedRecipientsResponse) => void;
    let attempts = 0;
    const loadAuthorized = vi.fn(() => {
      attempts += 1;
      if (attempts === 1) return new Promise<AuthorizedRecipientsResponse>((resolve) => { resolveAuthorized = resolve; });
      return Promise.resolve({ recipients: defaultAuthorizedRecipients });
    });
    const saveAuthorized = vi.fn(async () => {
      throw new ApiError(422, 'test authorized recipients[0].name must be a non-empty string');
    });
    const loadingRender = renderOperations(async () => ({ operations: [sentOperation] }), { loadAuthorizedRecipients: loadAuthorized, saveAuthorizedRecipients: saveAuthorized });
    await waitFor(() => expect(operationsTable()).toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: /Destinatarios autorizados/ }));
    const dialog = await screen.findByRole('dialog', { name: 'Destinatarios autorizados' });
    expect(within(dialog).getByText('Cargando los destinatarios autorizados…')).toBeInTheDocument();
    resolveAuthorized({ recipients: defaultAuthorizedRecipients });
    expect(await within(dialog).findByLabelText('Nombre 1')).toHaveValue('Guardia');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Guardar cambios' }));
    expect(await within(dialog).findByText('No pudimos guardar los destinatarios autorizados')).toBeInTheDocument();
    expect(within(dialog).getByText('test authorized recipients[0].name must be a non-empty string')).toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: 'Guardar cambios' })).toBeEnabled();
    loadingRender.unmount();

    let failLoad = true;
    const retryLoad = vi.fn(async (): Promise<AuthorizedRecipientsResponse> => {
      if (failLoad) { failLoad = false; throw new Error('network'); }
      return { recipients: defaultAuthorizedRecipients };
    });
    renderOperations(async () => ({ operations: [sentOperation] }), { loadAuthorizedRecipients: retryLoad });
    await waitFor(() => expect(operationsTable()).toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: /Destinatarios autorizados/ }));
    const errorDialog = await screen.findByRole('dialog', { name: 'Destinatarios autorizados' });
    expect(await within(errorDialog).findByText('No pudimos cargar los destinatarios autorizados')).toBeInTheDocument();
    fireEvent.click(within(errorDialog).getByRole('button', { name: 'Reintentar' }));
    await waitFor(() => expect(retryLoad).toHaveBeenCalledTimes(2));
    expect(await within(errorDialog).findByLabelText('Nombre 1')).toHaveValue('Guardia');
  });

  it('shows the authorized-recipients permission denied state in management and send dialogs', async () => {
    renderOperations(async () => ({ operations: [sentOperation] }), {
      loadAuthorizedRecipients: async () => { throw new ApiError(403, 'Forbidden'); },
    });
    await waitFor(() => expect(operationsTable()).toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: /Destinatarios autorizados/ }));
    const management = await screen.findByRole('dialog', { name: 'Destinatarios autorizados' });
    expect(await within(management).findByText('No tienes permiso para configurar los destinatarios autorizados')).toBeInTheDocument();
    expect(within(management).queryByRole('button', { name: 'Guardar cambios' })).not.toBeInTheDocument();
    fireEvent.click(within(management).getByRole('button', { name: 'Cerrar' }));

    fireEvent.click(screen.getByRole('button', { name: 'Enviar prueba' }));
    const sendDialog = await screen.findByRole('dialog', { name: 'Envío de prueba' });
    expect(await within(sendDialog).findByText('No tienes permiso para enviar pruebas')).toBeInTheDocument();
    expect(within(sendDialog).queryByLabelText('Destinatario')).not.toBeInTheDocument();
    expect(within(sendDialog).getByRole('button', { name: 'Enviar prueba' })).toBeDisabled();
  });

  it('shows the grouped partial delivery state, per-channel errors and keeps retries and attempts detail', async () => {
    const sent = notificationOperation({
      id: 31,
      recipient: '+56911112222',
      channel: 'whatsapp',
      status: 'sent',
      source_entity: 'case',
      source_id: '77',
      error: null,
      attempts: 1,
      max_attempts: 3,
      attempts_log: [notificationAttempt({ attempt_number: 1, status: 'sent', external_id: 'wamid.77', provider_status: 'delivered' })],
    });
    const failed = notificationOperation({
      id: 32,
      recipient: 'ops@example.com',
      channel: 'email',
      status: 'failed',
      source_entity: 'case',
      source_id: '77',
      error: 'smtp rejected',
      provider_status: 'failed',
      provider_error: 'Mailbox unavailable',
      action: 'retry',
      attempts: 2,
      max_attempts: 3,
      attempts_log: [
        notificationAttempt({ attempt_number: 1, status: 'failed', error: 'smtp rejected', external_id: null, provider_status: 'failed', provider_error: 'Mailbox unavailable' }),
        notificationAttempt({ attempt_number: 2, status: 'failed', error: 'smtp rejected', external_id: null, provider_status: null, provider_error: null }),
      ],
    });
    renderOperations(async () => ({
      operations: [sent, failed],
      groups: [{
        event_id: 77,
        operation_ids: [31, 32],
        status: 'partial',
        total: 2,
        sent: 1,
        failed: 1,
        failures: [{ operation_id: 32, channel: 'email', recipient: 'ops@example.com', error: 'smtp rejected' }],
      }],
    }));
    await waitFor(() => expect(operationsTable()).toBeInTheDocument());
    const rows = Array.from(operationsTable().querySelectorAll('tbody tr'));
    const sentRow = rows.find((row) => row.querySelector('.automation-recipes__operation-recipient')?.textContent === '+56911112222') as HTMLElement;
    const failedRow = rows.find((row) => row.querySelector('.automation-recipes__operation-recipient')?.textContent === 'ops@example.com') as HTMLElement;
    expect(within(sentRow).getByText('Evento #77')).toBeInTheDocument();
    expect(within(sentRow).getByText('Entrega parcial (1/2 enviados)')).toBeInTheDocument();
    expect(within(failedRow).getByText('Entrega parcial (1/2 enviados)')).toBeInTheDocument();
    expect(within(failedRow).getByText('smtp rejected')).toBeInTheDocument();
    expect(within(failedRow).getByText(/Email ops@example.com: smtp rejected/)).toBeInTheDocument();
    expect(within(failedRow).getByText(/Email ops@example.com: smtp rejected \(sin recuperación\)/)).toBeInTheDocument();
    expect(within(failedRow).getByText('Email')).toBeInTheDocument();
    expect(within(failedRow).getByRole('button', { name: 'Reintentar' })).toBeEnabled();
    fireEvent.click(within(failedRow).getByRole('button', { name: 'Ver intentos' }));
    const dialog = await screen.findByRole('dialog', { name: 'Intentos de envío' });
    expect(within(dialog).getByText('Intento 1')).toBeInTheDocument();
    expect(within(dialog).getByText('Intento 2')).toBeInTheDocument();
    expect(within(dialog).getAllByText('smtp rejected')).toHaveLength(2);
  });

  it('reports complete only when every operation in the group was delivered', async () => {
    const whatsapp = notificationOperation({
      id: 41,
      recipient: '+56911112222',
      channel: 'whatsapp',
      status: 'sent',
      provider_status: 'delivered',
      action: null,
    });
    const email = notificationOperation({
      id: 42,
      recipient: 'ops@example.com',
      channel: 'email',
      status: 'sent',
      provider_status: 'read',
      action: null,
    });
    renderOperations(async () => ({
      operations: [whatsapp, email],
      groups: [{
        event_id: 91,
        operation_ids: [41, 42],
        status: 'complete',
        total: 2,
        sent: 2,
        failed: 0,
        recovered: 0,
        failures: [],
      }],
    } as unknown as NotificationOperationsResponse));
    await waitFor(() => expect(operationsTable()).toBeInTheDocument());
    expect(within(operationsRow('+56911112222')).getByText('Entrega completa (2/2)')).toBeInTheDocument();
    expect(within(operationsRow('ops@example.com')).getByText('Entrega completa (2/2)')).toBeInTheDocument();
  });

  it('shows a late provider failure recovered by fallback as partial, naming the primary failure and recovery', async () => {
    const primary = notificationOperation({
      id: 51,
      recipient: '+56911112222',
      channel: 'whatsapp',
      status: 'sent',
      provider_status: 'failed',
      provider_error: '131053: Media upload error',
      error: null,
      action: null,
    });
    const fallback = notificationOperation({
      id: 52,
      recipient: 'backup@example.com',
      channel: 'email',
      status: 'sent',
      provider_status: 'delivered',
      error: null,
      action: null,
    });
    renderOperations(async () => ({
      operations: [primary, fallback],
      groups: [{
        event_id: 92,
        operation_ids: [51, 52],
        status: 'partial',
        total: 2,
        sent: 1,
        failed: 1,
        recovered: 1,
        failures: [{
          operation_id: 51,
          channel: 'whatsapp',
          recipient: '+56911112222',
          error: '131053: Media upload error',
          provider_status: 'failed',
          recovered: true,
          recovery: { operation_id: 52, channel: 'email', recipient: 'backup@example.com' },
        }],
      }],
    } as unknown as NotificationOperationsResponse));
    await waitFor(() => expect(operationsTable()).toBeInTheDocument());
    const primaryRow = operationsRow('+56911112222');
    const fallbackRow = operationsRow('backup@example.com');
    expect(within(primaryRow).queryByText(/Entrega completa/)).not.toBeInTheDocument();
    expect(within(primaryRow).getByText('Entrega parcial · recuperada por respaldo (1/2 enviados)')).toBeInTheDocument();
    expect(within(fallbackRow).getByText('Entrega parcial · recuperada por respaldo (1/2 enviados)')).toBeInTheDocument();
    expect(within(primaryRow).getByText(/WhatsApp \+56911112222: 131053: Media upload error \(recuperada por respaldo: Email backup@example.com\)/)).toBeInTheDocument();
    expect(within(primaryRow).getByText('Fallido')).toBeInTheDocument();
  });

  it('sends per-channel controlled tests only to the separate authorized list, never installation recipients', async () => {
    const installationWithOtherRecipients: AutomationInstallation = {
      ...adminInstallation,
      id: 70,
      parameters: {
        channels: ['whatsapp', 'email'],
        send_modality: 'simultaneous',
        recipient_whatsapps: ['+56999999999'],
        recipient_emails: ['team-only@example.com'],
      },
      enabled: true,
    };
    const created = notificationOperation({ id: 71, recipient: 'ops@example.com', channel: 'email', source_entity: 'test', status: 'sent', provider_status: 'delivered' });
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      if (String(input) === '/panel/api/notification-operations/test' && init?.method === 'POST') return json({ ok: true, operation: created });
      throw new Error(`unexpected fetch ${String(input)}`);
    });
    const saveAuthorized = vi.fn(async (recipients: AuthorizedTestRecipient[]) => ({ recipients }));
    render(<ToastProvider><AutomationRecipesPage
      initialTab="operations"
      loadRecipes={async () => ({ recipes: [recipes[0], adminRecipe] })}
      loadInstallations={async () => ({ installations: [installationWithOtherRecipients] })}
      loadMetaTemplates={loadNoTemplates}
      loadNotificationOperations={async () => ({ operations: [] })}
      loadAuthorizedRecipients={async () => ({ recipients: defaultAuthorizedRecipients })}
      saveAuthorizedRecipients={saveAuthorized}
    /></ToastProvider>);
    expect(await screen.findByRole('button', { name: /Destinatarios autorizados/ })).toHaveTextContent('2');
    fireEvent.click(screen.getByRole('button', { name: 'Enviar prueba' }));
    const dialog = await screen.findByRole('dialog', { name: 'Envío de prueba' });
    const channel = within(dialog).getByLabelText('Canal');
    const whatsappRecipient = await within(dialog).findByLabelText('Destinatario');
    expect(within(whatsappRecipient).getByRole('option', { name: 'Guardia — +56912345678' })).toBeInTheDocument();
    expect(within(whatsappRecipient).queryByRole('option', { name: /\+56999999999/ })).not.toBeInTheDocument();
    fireEvent.change(channel, { target: { value: 'email' } });
    const emailRecipient = within(dialog).getByLabelText('Destinatario');
    expect(within(emailRecipient).getByRole('option', { name: 'Operaciones — ops@example.com' })).toBeInTheDocument();
    expect(within(emailRecipient).queryByRole('option', { name: /team-only@example.com/ })).not.toBeInTheDocument();
    fireEvent.change(emailRecipient, { target: { value: 'ops@example.com' } });
    fireEvent.change(within(dialog).getByLabelText('Mensaje'), { target: { value: 'Prueba por canal' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Enviar prueba' }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/panel/api/notification-operations/test', expect.objectContaining({
      method: 'POST',
      body: JSON.stringify({ channel: 'email', recipient: 'ops@example.com', message: 'Prueba por canal' }),
    })));
    expect(saveAuthorized).not.toHaveBeenCalled();
  });
});
