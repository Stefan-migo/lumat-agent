import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { CostHistoryCard } from "./CostHistoryCard";
import type { CostHistoryResponse } from "../../types";

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

function history(overrides: Partial<CostHistoryResponse> = {}): CostHistoryResponse {
  return {
    range: "month",
    timezone: "America/Santiago",
    from: "2026-12-01",
    to: "2026-12-30",
    bucket: "day",
    series: [
      {
        start: "2026-12-01", chatbot_usd: 0.3, assistant_usd: 0.1, other_usd: 0.05,
        llm_usd: 0.45, meta_usd: 0.05, total_usd: 0.5, unknown_events: 0,
      },
      {
        start: "2026-12-02", chatbot_usd: 0.6, assistant_usd: 0.2, other_usd: 0.0,
        llm_usd: 0.8, meta_usd: 0.1, total_usd: 0.9, unknown_events: 0,
      },
    ],
    totals: {
      chatbot_usd: 0.9, assistant_usd: 0.3, other_usd: 0.05,
      llm_usd: 1.25, meta_usd: 0.15, total_usd: 1.4, unknown_events: 0,
    },
    previous: {
      from: "2026-11-01", to: "2026-11-30", total_usd: 1.0,
      delta_percent: 40.0, available: true,
    },
    lifetime: {
      total_usd: 12.5, llm_usd: 10.0, meta_usd: 2.5, first_recorded_date: "2026-09-11",
    },
    tokens: { prompt: 12000, completion: 4500, partial: true },
    coverage: {
      history_start: "2026-09-11", partial: false, unknown_rate_events: 0,
      reconstructed_events: 0, includes_legacy: false,
    },
    ...overrides,
  };
}

function mockFetch(handler: (url: string, init?: RequestInit) => Response | Promise<Response>) {
  return vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => Promise.resolve(handler(String(input), init)));
}

afterEach(() => vi.restoreAllMocks());

describe("CostHistoryCard", () => {
  it("shows a loading skeleton and then the estimated summary and coverage note", async () => {
    let resolve!: (response: Response) => void;
    const pending = new Promise<Response>((done) => { resolve = done; });
    mockFetch(() => pending);

    render(<CostHistoryCard />);

    expect(screen.getByRole("status")).toHaveTextContent("Cargando histórico de gasto");
    resolve(json(history()));

    expect(await screen.findByText("Gasto estimado del periodo")).toBeInTheDocument();
    const summary = screen.getByRole("region", { name: "Resumen del periodo" });
    expect(within(summary).getByText("Gasto estimado del periodo")).toBeInTheDocument();
    expect(within(summary).getAllByText("USD 1.4000").length).toBeGreaterThan(0);
    expect(within(summary).getByText("Periodo anterior")).toBeInTheDocument();
    expect(within(summary).getAllByText("USD 1.0000").length).toBeGreaterThan(0);
    expect(within(summary).getByText(/Variación: \+40\.0%/)).toBeInTheDocument();
    expect(within(summary).getByText("Acumulado total")).toBeInTheDocument();
    expect(within(summary).getByText("USD 12.5000")).toBeInTheDocument();
    expect(within(summary).getByText("Desde 11 sep 2026")).toBeInTheDocument();

    const coverage = screen.getByRole("region", { name: "Notas de cobertura" });
    expect(coverage).toHaveTextContent(/estimaciones/i);
    expect(coverage).toHaveTextContent(/Información disponible desde el 11 sep 2026/i);
    expect(coverage).toHaveTextContent(/consumo externo a Lumat/i);
    expect(coverage).toHaveTextContent(/API key compartida/i);
    expect(coverage).not.toHaveTextContent(/facturado/i);
  });

  it("fetches the default month range and switches periods", async () => {
    const fetchMock = mockFetch((url) => json(history({ range: url.includes("range=week") ? "week" : "month" })));
    const user = userEvent.setup();
    render(<CostHistoryCard />);

    await screen.findByText("Gasto estimado del periodo");
    expect(fetchMock).toHaveBeenCalledWith("/panel/api/costs/history?range=month", expect.anything());
    expect(screen.getByRole("button", { name: "Mes" })).toHaveAttribute("aria-pressed", "true");

    await user.click(screen.getByRole("button", { name: "Semana" }));

    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith("/panel/api/costs/history?range=week", expect.anything()));
    expect(screen.getByRole("button", { name: "Semana" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: "Mes" })).toHaveAttribute("aria-pressed", "false");
  });

  it("requests a custom range with inclusive from/to dates", async () => {
    const fetchMock = mockFetch((url) => {
      const params = new URL(url, "http://localhost").searchParams;
      return json(history({
        range: params.get("range") === "custom" ? "custom" : "month",
        from: params.get("from") ?? "2026-12-01",
        to: params.get("to") ?? "2026-12-30",
      }));
    });
    const user = userEvent.setup();
    render(<CostHistoryCard />);
    await screen.findByText("Gasto estimado del periodo");

    await user.click(screen.getByRole("button", { name: "Personalizado" }));
    const from = await screen.findByLabelText("Desde");
    const to = screen.getByLabelText("Hasta");
    expect(from).toHaveValue("2026-12-01");
    expect(to).toHaveValue("2026-12-30");

    fireEvent.change(from, { target: { value: "2026-11-01" } });
    fireEvent.change(to, { target: { value: "2026-11-15" } });

    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(
      "/panel/api/costs/history?range=custom&from=2026-11-01&to=2026-11-15",
      expect.anything(),
    ));

    const callsBeforeInvalid = fetchMock.mock.calls.length;
    fireEvent.change(from, { target: { value: "2026-11-20" } });
    expect(screen.getByText(/fecha de inicio debe ser anterior o igual/i)).toBeInTheDocument();
    expect(fetchMock.mock.calls.length).toBe(callsBeforeInvalid);
  });

  it("shows an empty state when the period has no registered consumption", async () => {
    mockFetch(() => json(history({
      series: [],
      totals: { chatbot_usd: 0, assistant_usd: 0, other_usd: 0, llm_usd: 0, meta_usd: 0, total_usd: 0, unknown_events: 0 },
      lifetime: { total_usd: 0, llm_usd: 0, meta_usd: 0, first_recorded_date: null },
      tokens: { prompt: 0, completion: 0, partial: true },
      coverage: { history_start: null, partial: false, unknown_rate_events: 0, reconstructed_events: 0, includes_legacy: false },
    })));
    render(<CostHistoryCard />);

    expect(await screen.findByText("Sin consumo registrado")).toBeInTheDocument();
    expect(screen.getByText(/No hay gasto estimado registrado en el periodo/i)).toBeInTheDocument();
    expect(screen.queryByRole("table", { name: /desglose del gasto estimado/i })).not.toBeInTheDocument();
  });

  it("shows an error with retry and recovers on the second request", async () => {
    let attempts = 0;
    mockFetch(() => {
      attempts += 1;
      return attempts === 1
        ? new Response(JSON.stringify({ detail: "boom" }), { status: 500, headers: { "Content-Type": "application/json" } })
        : json(history());
    });
    const user = userEvent.setup();
    render(<CostHistoryCard />);

    expect(await screen.findByRole("alert")).toHaveTextContent("No pudimos cargar el histórico de gasto");
    await user.click(screen.getByRole("button", { name: "Reintentar" }));

    expect(await screen.findByText("Gasto estimado del periodo")).toBeInTheDocument();
    expect(attempts).toBe(2);
  });

  it("does not invent a percentage when the previous comparison has no delta", async () => {
    mockFetch(() => json(history({
      previous: { from: "2026-11-01", to: "2026-11-30", total_usd: 0, delta_percent: null, available: true },
    })));
    render(<CostHistoryCard />);

    const summary = await screen.findByRole("region", { name: "Resumen del periodo" });
    const previous = within(summary).getByText("Periodo anterior").closest(".cost-history__secondary-item") as HTMLElement;
    expect(previous).toHaveTextContent("USD 0.0000");
    expect(previous).toHaveTextContent(/Sin comparación/i);
    expect(previous).not.toHaveTextContent(/NaN|Infinity|%/);
  });

  it("states partial coverage, unknown rates and reconstructed amounts without rendering unknown as $0", async () => {
    mockFetch(() => json(history({
      from: "2026-08-01",
      totals: { chatbot_usd: 0, assistant_usd: 0, other_usd: 0, llm_usd: 0, meta_usd: 0, total_usd: 0, unknown_events: 3 },
      previous: { from: "2026-07-02", to: "2026-07-31", total_usd: 0, delta_percent: null, available: false },
      coverage: {
        history_start: "2026-09-11", partial: true, unknown_rate_events: 3,
        reconstructed_events: 2, includes_legacy: true,
      },
    })));
    render(<CostHistoryCard />);

    expect(await screen.findByText("Cobertura parcial")).toBeInTheDocument();
    const coverage = screen.getByRole("region", { name: "Notas de cobertura" });
    expect(coverage).toHaveTextContent(/3 eventos.*sin tarifa conocida/i);
    expect(coverage).toHaveTextContent(/no se incluyen/i);
    expect(coverage).toHaveTextContent(/2 montos reconstruidos/i);
    expect(coverage).toHaveTextContent(/no.*tarifas históricas verificadas/i);
    expect(coverage).toHaveTextContent(/cobertura parcial/i);
    expect(screen.queryByText("Sin consumo registrado")).not.toBeInTheDocument();

    const summary = screen.getByRole("region", { name: "Resumen del periodo" });
    expect(within(summary).getAllByText("No disponible").length).toBeGreaterThan(0);
    expect(within(summary).queryByText("USD 0.0000")).not.toBeInTheDocument();
  });

  it("renders the full breakdown with amounts, percentage shares and partial tokens", async () => {
    mockFetch(() => json(history()));
    render(<CostHistoryCard />);

    const breakdown = await screen.findByRole("table", { name: /desglose del gasto estimado/i });
    const expectedRows: Array<[string, string, string]> = [
      ["Chatbot WhatsApp", "USD 0.9000", "64.3%"],
      ["Asistente interno", "USD 0.3000", "21.4%"],
      ["Otros procesos LLM", "USD 0.0500", "3.6%"],
      ["Subtotal LLM", "USD 1.2500", "89.3%"],
      ["Tarifas Meta / WhatsApp", "USD 0.1500", "10.7%"],
      ["Total estimado", "USD 1.4000", "100.0%"],
    ];
    for (const [label, amount, share] of expectedRows) {
      const row = within(breakdown).getByRole("row", { name: new RegExp(label.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")) });
      expect(row).toHaveTextContent(amount);
      expect(row).toHaveTextContent(share);
    }

    expect(screen.getByText(/Tokens registrados/)).toBeInTheDocument();
    expect(screen.getByText("Parcial")).toBeInTheDocument();
    expect(screen.getByText(/12\.000/)).toBeInTheDocument();
    expect(screen.getByText(/4\.500/)).toBeInTheDocument();
  });

  it("exposes a visually hidden table equivalent for the bar chart", async () => {
    mockFetch(() => json(history()));
    render(<CostHistoryCard />);

    const chartTitle = await screen.findByRole("heading", { name: "Evolución del gasto estimado" });
    expect(chartTitle).toBeInTheDocument();
    const table = screen.getByRole("table", { name: /serie diaria del gasto estimado/i });
    expect(within(table).getAllByRole("row")).toHaveLength(3);
    expect(within(table).getByText("1 dic 2026")).toBeInTheDocument();
    expect(within(table).getByText("2 dic 2026")).toBeInTheDocument();
    expect(table).toHaveTextContent("USD 0.5000");
    expect(table).toHaveTextContent("USD 0.9000");
  });

  it("labels an unknown-rate-only bucket instead of rendering it as USD 0", async () => {
    mockFetch(() =>
      json(
        history({
          series: [
            {
              start: "2026-12-01", chatbot_usd: 0, assistant_usd: 0, other_usd: 0,
              llm_usd: 0, meta_usd: 0, total_usd: 0, unknown_events: 3,
            },
            {
              start: "2026-12-02", chatbot_usd: 0.6, assistant_usd: 0.2, other_usd: 0.0,
              llm_usd: 0.8, meta_usd: 0.1, total_usd: 0.9, unknown_events: 0,
            },
          ],
          totals: {
            chatbot_usd: 0.6, assistant_usd: 0.2, other_usd: 0,
            llm_usd: 0.8, meta_usd: 0.1, total_usd: 0.9, unknown_events: 3,
          },
        }),
      ),
    );
    render(<CostHistoryCard />);

    const table = await screen.findByRole("table", { name: /serie diaria del gasto estimado/i });
    const unknownRow = within(table).getByRole("row", { name: /1 dic 2026/ });
    const unknownCells = within(unknownRow).getAllByRole("cell");
    // The bucket total is unknown, never $0; the unknown-event count stays visible.
    expect(unknownCells[unknownCells.length - 2]).toHaveTextContent("Sin tarifa");
    expect(unknownCells[unknownCells.length - 1]).toHaveTextContent("3");
    expect(screen.getByTitle("1 dic 2026: Sin tarifa")).toBeInTheDocument();
    const knownRow = within(table).getByRole("row", { name: /2 dic 2026/ });
    expect(knownRow).toHaveTextContent("USD 0.9000");
  });
});

describe("CostHistoryCard coverage disclosure (F4 refinement)", () => {
  it("keeps critical notes visible and folds method notes into the disclosure", async () => {
    mockFetch(() => json(history({ coverage: { history_start: "2026-08-15", partial: true, unknown_rate_events: 3, reconstructed_events: 2, includes_legacy: true }, totals: { chatbot_usd: 0.5, assistant_usd: 0.15, other_usd: 0, llm_usd: 0.65, meta_usd: 0.05, total_usd: 0.7, unknown_events: 3 } })));
    render(<CostHistoryCard />);
    const coverage = await screen.findByRole("region", { name: "Notas de cobertura" });
    // Visible list: estimate identification + partial coverage + unknown-rate note.
    const visible = coverage.querySelector(":scope > ul") as HTMLElement;
    expect(visible).toHaveTextContent(/estimaciones internas/i);
    expect(visible).toHaveTextContent(/cobertura parcial/i);
    expect(visible).toHaveTextContent(/sin tarifa conocida/i);
    // Disclosure: method and limitations.
    const details = coverage.querySelector("details") as HTMLElement;
    expect(details).not.toBeNull();
    expect(details).not.toHaveAttribute("open");
    expect(details.querySelector("summary")).toHaveTextContent("Cómo calculamos estos costos");
    expect(details).toHaveTextContent(/zona horaria del negocio/i);
    expect(details).toHaveTextContent(/consumo externo a Lumat/i);
    expect(details).toHaveTextContent(/montos reconstruidos/i);
  });
});
