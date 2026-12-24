import { afterEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { NotificationRecipientsSection } from "./NotificationRecipientsSection";
import type { NotificationRecipient, NotificationRecipientCategory } from "../../types";

const jsonResponse = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

const recipient = (overrides: Partial<NotificationRecipient> = {}): NotificationRecipient => ({
  id: 1,
  category: "emergencies",
  name: "Guardia",
  channel: "whatsapp",
  value: "+56912345678",
  created_by: "admin",
  updated_by: "admin",
  created_at: "2026-12-01T10:00:00Z",
  updated_at: "2026-12-01T10:00:00Z",
  ...overrides,
});

const category = (
  key: string,
  label: string,
  recipients: NotificationRecipient[] = [],
): NotificationRecipientCategory => ({
  category: key,
  label,
  missing: recipients.length === 0,
  recipients,
});

const baseCategories = (): NotificationRecipientCategory[] => [
  category("emergencies", "Emergencias", [recipient()]),
  category("emergency_reminders", "Recordatorios y escalamiento de emergencias", [
    recipient({ id: 2, category: "emergency_reminders", name: "Supervisor", channel: "email", value: "supervisor@example.com" }),
  ]),
  category("costs", "Alertas de costos", [recipient({ id: 3, category: "costs", name: "Costos", channel: "email", value: "costos@example.com" })]),
  category("operational", "Alertas operativas", [recipient({ id: 4, category: "operational", name: "Operaciones", channel: "whatsapp", value: "+56987654321" })]),
];

function mockFetch(handler: (url: string, init?: RequestInit) => Response | Promise<Response>) {
  return vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => handler(String(input), init));
}

const cardFor = (heading: string) =>
  screen.getByRole("heading", { name: heading }).closest(".card") as HTMLElement;

describe("NotificationRecipientsSection", () => {
  afterEach(() => vi.restoreAllMocks());

  it("renders the four categories with their labels, recipients, channel and value", async () => {
    mockFetch(() => jsonResponse({ categories: baseCategories() }));
    render(<NotificationRecipientsSection />);

    expect(await screen.findByRole("heading", { name: "Destinatarios de notificaciones" })).toBeInTheDocument();
    for (const label of [
      "Emergencias",
      "Recordatorios y escalamiento de emergencias",
      "Alertas de costos",
      "Alertas operativas",
    ]) {
      expect(screen.getByRole("heading", { name: label })).toBeInTheDocument();
    }

    const emergencies = cardFor("Emergencias");
    expect(within(emergencies).getByText("Guardia")).toBeInTheDocument();
    expect(within(emergencies).getByText("WhatsApp")).toBeInTheDocument();
    expect(within(emergencies).getByText("+56912345678")).toBeInTheDocument();
    expect(within(emergencies).getByText(/Creado por admin/)).toBeInTheDocument();

    const reminders = cardFor("Recordatorios y escalamiento de emergencias");
    expect(within(reminders).getByText("Supervisor")).toBeInTheDocument();
    expect(within(reminders).getByText("Email")).toBeInTheDocument();
    expect(within(reminders).getByText("supervisor@example.com")).toBeInTheDocument();
  });

  it("marks empty categories visibly and flags critical categories as unsafe", async () => {
    mockFetch(() => jsonResponse({
      categories: [
        category("emergencies", "Emergencias"),
        category("emergency_reminders", "Recordatorios y escalamiento de emergencias"),
        category("costs", "Alertas de costos"),
        category("operational", "Alertas operativas"),
      ],
    }));
    render(<NotificationRecipientsSection />);
    await screen.findByRole("heading", { name: "Destinatarios de notificaciones" });

    const emergencies = cardFor("Emergencias");
    expect(within(emergencies).getByText("Sin destinatarios")).toBeInTheDocument();
    expect(within(emergencies).getByText("Categoría crítica sin destinatarios")).toBeInTheDocument();
    expect(within(emergencies).getByText(/La atención de emergencias no se bloquea/)).toBeInTheDocument();

    const costs = cardFor("Alertas de costos");
    expect(within(costs).getByText("Sin destinatarios")).toBeInTheDocument();
    expect(within(costs).getByText("Sin destinatarios configurados")).toBeInTheDocument();
    expect(within(costs).queryByText("Categoría crítica sin destinatarios")).not.toBeInTheDocument();
  });

  it("creates a recipient with the exact payload and refreshes the list", async () => {
    let categories = baseCategories();
    categories[2] = category("costs", "Alertas de costos");
    const calls: Array<{ url: string; method: string; body?: string }> = [];
    mockFetch((url, init) => {
      const method = init?.method ?? "GET";
      calls.push({ url, method, body: typeof init?.body === "string" ? init.body : undefined });
      if (url === "/panel/api/notification-recipients" && method === "GET") {
        return jsonResponse({ categories });
      }
      if (url === "/panel/api/notification-recipients" && method === "POST") {
        const body = JSON.parse(String(init?.body)) as { category: string; name: string; channel: "whatsapp" | "email"; value: string };
        const created = recipient({ id: 10, ...body });
        categories = categories.map((item) => item.category === body.category
          ? { ...item, missing: false, recipients: [...item.recipients, created] }
          : item);
        return jsonResponse({ recipient: created }, 201);
      }
      return jsonResponse({ detail: "unexpected" }, 500);
    });
    const user = userEvent.setup();
    render(<NotificationRecipientsSection />);
    await screen.findByRole("heading", { name: "Destinatarios de notificaciones" });

    const costs = cardFor("Alertas de costos");
    await user.click(within(costs).getByRole("button", { name: "Agregar destinatario" }));
    const dialog = screen.getByRole("dialog", { name: "Agregar destinatario" });
    await user.type(within(dialog).getByLabelText("Nombre"), "Costos");
    await user.selectOptions(within(dialog).getByLabelText("Canal"), "email");
    await user.type(within(dialog).getByLabelText("Correo electrónico"), "costos@example.com");
    await user.click(within(dialog).getByRole("button", { name: "Agregar destinatario" }));

    await waitFor(() => expect(calls).toContainEqual({
      url: "/panel/api/notification-recipients",
      method: "POST",
      body: JSON.stringify({ category: "costs", name: "Costos", channel: "email", value: "costos@example.com" }),
    }));
    expect(await within(cardFor("Alertas de costos")).findByText("Costos")).toBeInTheDocument();
    expect(within(cardFor("Alertas de costos")).getByText("costos@example.com")).toBeInTheDocument();
    expect(calls.filter((call) => call.url === "/panel/api/notification-recipients" && call.method === "GET")).toHaveLength(2);
    expect(screen.queryByRole("dialog", { name: "Agregar destinatario" })).not.toBeInTheDocument();
  });

  it("edits a recipient and keeps its category while updating name, channel and value", async () => {
    let categories = baseCategories();
    const calls: Array<{ url: string; method: string; body?: string }> = [];
    mockFetch((url, init) => {
      const method = init?.method ?? "GET";
      calls.push({ url, method, body: typeof init?.body === "string" ? init.body : undefined });
      if (url === "/panel/api/notification-recipients" && method === "GET") return jsonResponse({ categories });
      if (url === "/panel/api/notification-recipients/1" && method === "PUT") {
        const body = JSON.parse(String(init?.body)) as { name: string; channel: "whatsapp" | "email"; value: string };
        const updated = recipient({ id: 1, category: "emergencies", ...body });
        categories = categories.map((item) => item.category === "emergencies"
          ? { ...item, recipients: item.recipients.map((row) => row.id === 1 ? updated : row) }
          : item);
        return jsonResponse({ recipient: updated });
      }
      return jsonResponse({ detail: "unexpected" }, 500);
    });
    const user = userEvent.setup();
    render(<NotificationRecipientsSection />);
    await screen.findByRole("heading", { name: "Destinatarios de notificaciones" });

    const emergencies = cardFor("Emergencias");
    const row = within(emergencies).getByText("Guardia").closest("tr") as HTMLElement;
    await user.click(within(row).getByRole("button", { name: "Editar" }));
    const dialog = screen.getByRole("dialog", { name: "Editar destinatario" });
    expect(within(dialog).getByLabelText("Nombre")).toHaveValue("Guardia");
    expect(within(dialog).getByLabelText("Número de WhatsApp")).toHaveValue("+56912345678");
    await user.clear(within(dialog).getByLabelText("Nombre"));
    await user.type(within(dialog).getByLabelText("Nombre"), "Guardia noche");
    await user.selectOptions(within(dialog).getByLabelText("Canal"), "email");
    await user.clear(within(dialog).getByLabelText("Correo electrónico"));
    await user.type(within(dialog).getByLabelText("Correo electrónico"), "guardia-noche@example.com");
    await user.click(within(dialog).getByRole("button", { name: "Guardar cambios" }));

    await waitFor(() => expect(calls).toContainEqual({
      url: "/panel/api/notification-recipients/1",
      method: "PUT",
      body: JSON.stringify({ name: "Guardia noche", channel: "email", value: "guardia-noche@example.com" }),
    }));
    expect(await within(cardFor("Emergencias")).findByText("Guardia noche")).toBeInTheDocument();
    expect(within(cardFor("Emergencias")).getByText("guardia-noche@example.com")).toBeInTheDocument();
    expect(within(cardFor("Emergencias")).getByText("Email")).toBeInTheDocument();
  });

  it("confirms deletion with the affected recipient and refreshes after the delete", async () => {
    let categories = baseCategories();
    const calls: Array<{ url: string; method: string }> = [];
    mockFetch((url, init) => {
      const method = init?.method ?? "GET";
      calls.push({ url, method });
      if (url === "/panel/api/notification-recipients" && method === "GET") return jsonResponse({ categories });
      if (url === "/panel/api/notification-recipients/1" && method === "DELETE") {
        categories = categories.map((item) => item.category === "emergencies"
          ? { ...item, missing: true, recipients: [] }
          : item);
        return jsonResponse({ ok: true });
      }
      return jsonResponse({ detail: "unexpected" }, 500);
    });
    const user = userEvent.setup();
    render(<NotificationRecipientsSection />);
    await screen.findByRole("heading", { name: "Destinatarios de notificaciones" });

    const emergencies = cardFor("Emergencias");
    const row = within(emergencies).getByText("Guardia").closest("tr") as HTMLElement;
    await user.click(within(row).getByRole("button", { name: "Eliminar" }));
    const dialog = screen.getByRole("dialog", { name: "Eliminar destinatario" });
    expect(within(dialog).getByText(/Guardia/)).toBeInTheDocument();
    expect(within(dialog).getByText(/\+56912345678/)).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "Eliminar destinatario" }));

    await waitFor(() => expect(calls).toContainEqual({
      url: "/panel/api/notification-recipients/1",
      method: "DELETE",
    }));
    await waitFor(() => expect(within(cardFor("Emergencias")).queryByText("Guardia")).not.toBeInTheDocument());
    expect(within(cardFor("Emergencias")).getByText("Categoría crítica sin destinatarios")).toBeInTheDocument();
  });

  it("shows a 422 duplicate error beside the value field and keeps the dialog open", async () => {
    const calls: Array<{ url: string; method: string }> = [];
    mockFetch((url, init) => {
      const method = init?.method ?? "GET";
      calls.push({ url, method });
      if (url === "/panel/api/notification-recipients" && method === "GET") {
        return jsonResponse({ categories: baseCategories() });
      }
      return jsonResponse({
        detail: {
          code: "duplicate_recipient",
          field: "value",
          message: "duplicate recipient for emergencies whatsapp: +56912345678",
        },
      }, 422);
    });
    const user = userEvent.setup();
    render(<NotificationRecipientsSection />);
    await screen.findByRole("heading", { name: "Destinatarios de notificaciones" });

    const emergencies = cardFor("Emergencias");
    await user.click(within(emergencies).getByRole("button", { name: "Agregar destinatario" }));
    const dialog = screen.getByRole("dialog", { name: "Agregar destinatario" });
    await user.type(within(dialog).getByLabelText("Nombre"), "Duplicado");
    await user.type(within(dialog).getByLabelText("Número de WhatsApp"), "+56912345678");
    await user.click(within(dialog).getByRole("button", { name: "Agregar destinatario" }));

    expect(await within(dialog).findByText("duplicate recipient for emergencies whatsapp: +56912345678")).toBeInTheDocument();
    expect(within(dialog).getByLabelText("Número de WhatsApp")).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByRole("dialog", { name: "Agregar destinatario" })).toBeInTheDocument();
    expect(calls.filter((call) => call.method === "GET")).toHaveLength(1);
  });

  it("shows a 422 validation error as it arrives and keeps the entered data", async () => {
    mockFetch((_url, init) => {
      if (!init?.method) return jsonResponse({ categories: baseCategories() });
      return jsonResponse({
        detail: { code: "invalid_value", field: "value", message: "not a valid phone number" },
      }, 422);
    });
    const user = userEvent.setup();
    render(<NotificationRecipientsSection />);
    await screen.findByRole("heading", { name: "Destinatarios de notificaciones" });

    await user.click(within(cardFor("Alertas operativas")).getByRole("button", { name: "Agregar destinatario" }));
    const dialog = screen.getByRole("dialog", { name: "Agregar destinatario" });
    await user.type(within(dialog).getByLabelText("Nombre"), "Guardia");
    await user.type(within(dialog).getByLabelText("Número de WhatsApp"), "abc");
    await user.click(within(dialog).getByRole("button", { name: "Agregar destinatario" }));

    expect(await within(dialog).findByText("not a valid phone number")).toBeInTheDocument();
    expect(within(dialog).getByLabelText("Nombre")).toHaveValue("Guardia");
    expect(within(dialog).getByLabelText("Número de WhatsApp")).toHaveValue("abc");
  });

  it("shows loading and error states, and retries the load", async () => {
    let resolveFirst!: (response: Response) => void;
    const pending = new Promise<Response>((resolve) => { resolveFirst = resolve; });
    let attempt = 0;
    mockFetch(() => {
      attempt += 1;
      if (attempt === 1) return pending;
      if (attempt === 2) return jsonResponse({ detail: "failure" }, 503);
      return jsonResponse({ categories: baseCategories() });
    });
    render(<NotificationRecipientsSection />);

    expect(screen.getByText("Cargando destinatarios")).toBeInTheDocument();
    resolveFirst(jsonResponse({ detail: "failure" }, 503));
    expect(await screen.findByText("No pudimos cargar los destinatarios")).toBeInTheDocument();

    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Reintentar" }));
    expect(await screen.findByText("No pudimos cargar los destinatarios")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Reintentar" }));
    expect(await screen.findByText("Guardia")).toBeInTheDocument();
  });

  it("hides mutating controls and never fetches for non-admin roles", () => {
    const fetchSpy = mockFetch(() => jsonResponse({ categories: baseCategories() }));
    render(<NotificationRecipientsSection role="operador" />);

    expect(screen.getByText("No tienes permiso para configurar los destinatarios")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Agregar destinatario" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Editar" })).not.toBeInTheDocument();
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it("shows the admin-only state when the API answers 403", async () => {
    mockFetch(() => jsonResponse({ detail: "admin role required" }, 403));
    render(<NotificationRecipientsSection />);

    expect(await screen.findByText("No tienes permiso para configurar los destinatarios")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Agregar destinatario" })).not.toBeInTheDocument();
  });
});
