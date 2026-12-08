import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { ConversationSummary } from "./ConversationSummary";

describe("ConversationSummary captured fields", () => {
  it("renders only allowed rows in contract order and omits absent fields", () => {
    render(<ConversationSummary
      summary="Cliente: Ana. Datos capturados: datos antiguos. Motivo: No enciende. Clasificación: urgente. Siguiente paso: coordinar."
      captured={{ failure: " No enciende ", phone: "+56912345678", address: "Av. Italia 10", name: "Ana", equipment: "Calefón", email: "ana@example.com", comuna: "Ñuñoa" }}
    />);

    const summary = document.querySelector(".conversation-summary__segments") as HTMLElement;
    const capturedSegment = within(summary).getByText("Datos capturados", { selector: "dt" }).parentElement as HTMLElement;
    expect(Array.from(capturedSegment.querySelectorAll("dd dt")).map((label) => label.textContent)).toEqual([
      "Nombre", "Correo", "Teléfono", "Comuna", "Dirección", "Equipo", "Problema",
    ]);
    expect(within(capturedSegment).getByText("Av. Italia 10", { selector: "dd" })).toBeInTheDocument();
    const motiveSegment = within(summary).getByText("Motivo", { selector: "dt" }).parentElement as HTMLElement;
    expect(within(motiveSegment).getByText("No enciende", { selector: "dd" })).toBeInTheDocument();
    const classificationSegment = within(summary).getByText("Clasificación", { selector: "dt" }).parentElement as HTMLElement;
    expect(within(classificationSegment).getByText("urgente", { selector: "dd" })).toBeInTheDocument();
    const nextStepSegment = within(summary).getByText("Siguiente paso", { selector: "dt" }).parentElement as HTMLElement;
    expect(within(nextStepSegment).getByText("coordinar", { selector: "dd" })).toBeInTheDocument();
  });

  it("normalizes aliases once, preferring canonical keys and declared alias order", () => {
    render(<ConversationSummary
      summary="Datos capturados: texto original."
      captured={{ name: " Ana ", nombre: "Alias", correo: "ana@example.com", telefono: " +56911111111 ", phone_e164: "+56922222222", address: "Av. Uno, 123", direccion: "Av. Dos", tipo_equipo: "Calefón" }}
    />);

    const summary = document.querySelector(".conversation-summary__segments") as HTMLElement;
    const capturedSegment = within(summary).getByText("Datos capturados", { selector: "dt" }).parentElement as HTMLElement;
    expect(within(capturedSegment).getAllByText("Nombre", { selector: "dt" })).toHaveLength(1);
    expect(within(capturedSegment).getByText("Ana", { selector: "dd" })).toBeInTheDocument();
    expect(within(capturedSegment).getByText("ana@example.com", { selector: "dd" })).toBeInTheDocument();
    expect(within(capturedSegment).getByText("+56911111111", { selector: "dd" })).toBeInTheDocument();
    expect(within(capturedSegment).getByText("Av. Uno, 123", { selector: "dd" })).toBeInTheDocument();
    expect(within(capturedSegment).getByText("Calefón", { selector: "dd" })).toBeInTheDocument();
    expect(within(capturedSegment).queryByText("Alias")).not.toBeInTheDocument();
    expect(within(capturedSegment).queryByText("+56922222222")).not.toBeInTheDocument();
    expect(within(capturedSegment).queryByText("Av. Dos")).not.toBeInTheDocument();
  });

  it("ignores unknown keys and non-scalar, null, and blank values", () => {
    render(<ConversationSummary
      summary="Datos capturados: texto heredado."
      captured={{ unknown: "No mostrar", name: "  ", email: null, phone: { value: "x" }, comuna: ["Ñuñoa"], address: "  ", equipment: 0, failure: false } as unknown as Record<string, string>}
    />);

    const summary = document.querySelector(".conversation-summary__segments") as HTMLElement;
    const capturedSegment = within(summary).getByText("Datos capturados", { selector: "dt" }).parentElement as HTMLElement;
    expect(within(capturedSegment).getByText("Equipo", { selector: "dt" })).toBeInTheDocument();
    expect(within(capturedSegment).getByText("0", { selector: "dd" })).toBeInTheDocument();
    expect(within(capturedSegment).getByText("Problema", { selector: "dt" })).toBeInTheDocument();
    expect(within(capturedSegment).getByText("false", { selector: "dd" })).toBeInTheDocument();
    expect(within(capturedSegment).queryByText("No mostrar")).not.toBeInTheDocument();
    expect(within(capturedSegment).queryByText("Nombre", { selector: "dt" })).not.toBeInTheDocument();
    expect(within(capturedSegment).queryByText("Correo", { selector: "dt" })).not.toBeInTheDocument();
    expect(within(capturedSegment).queryByText("Dirección", { selector: "dt" })).not.toBeInTheDocument();
  });

  it.each([undefined, null, {}])("preserves the original markup and text when captured is %s", (captured) => {
    const { container } = render(<ConversationSummary summary="Datos capturados: texto original, intacto." captured={captured as never} />);

    const value = container.querySelector(".conversation-summary__segment:last-child .conversation-summary__value");
    expect(value).toHaveTextContent("texto original, intacto");
    expect(container.querySelectorAll(".conversation-summary__segment")).toHaveLength(1);
    expect(container.querySelector(".conversation-summary__value")).toHaveTextContent("texto original, intacto");
  });

  it("preserves commas and line breaks in values", () => {
    render(<ConversationSummary summary="Datos capturados: antiguo." captured={{ address: "Av. Libertador 123, depto 4", failure: "No enfría\n desde ayer" }} />);

    const summary = document.querySelector(".conversation-summary__segments") as HTMLElement;
    const capturedSegment = within(summary).getByText("Datos capturados", { selector: "dt" }).parentElement as HTMLElement;
    expect(within(capturedSegment).getByText("Av. Libertador 123, depto 4", { selector: "dd" })).toBeInTheDocument();
    expect(Array.from(capturedSegment.querySelectorAll("dd dd")).find((value) => value.textContent === "No enfría\n desde ayer")).toBeInTheDocument();
  });

  it("keeps legacy leading prose and still shows the captured rows", () => {
    const fallback = <p className="conversation-summary__fallback">Nota libre. Datos capturados: original.</p>;
    const { container } = render(<ConversationSummary summary="Nota libre. Datos capturados: original." captured={{ name: "Ana" }} fallback={fallback} />);

    // The prose is never dropped...
    expect(container).toHaveTextContent("Nota libre. Datos capturados: original.");
    // ...and the fields we do have still render instead of being ignored.
    const summary = container.querySelector(".conversation-summary__segments") as HTMLElement;
    expect(within(summary).getByText("Datos capturados", { selector: "dt" })).toBeInTheDocument();
    expect(within(summary).getByText("Ana", { selector: "dd" })).toBeInTheDocument();
  });

  it("adds the captured block after Motivo when the summary omits it", () => {
    const { container } = render(<ConversationSummary summary="Motivo: No enciende. Siguiente paso: coordinar." captured={{ name: "Ana", telefono: "+56911111111" }} />);

    const outer = container.querySelector(".conversation-summary__segments") as HTMLElement;
    const labels = Array.from(outer.querySelectorAll(":scope > .conversation-summary__segment > .conversation-summary__label")).map((node) => node.textContent);
    // The summary contract places captured data right after the motive.
    expect(labels).toEqual(["Motivo", "Datos capturados", "Siguiente paso"]);
    expect(container).toHaveTextContent("No enciende");
    expect(container).toHaveTextContent("coordinar");
    expect(screen.getByText("Ana", { selector: "dd" })).toBeInTheDocument();
  });

  it("shows the captured rows when the summary is empty without leaving an empty paragraph", () => {
    const { container } = render(<ConversationSummary summary="" captured={{ name: "Ana", address: "Av. Italia 10, Ñuñoa" }} />);

    expect(container.querySelector(".conversation-summary__fallback")).toBeNull();
    const summary = container.querySelector(".conversation-summary__segments") as HTMLElement;
    expect(within(summary).getByText("Nombre", { selector: "dt" })).toBeInTheDocument();
    expect(within(summary).getByText("Av. Italia 10, Ñuñoa", { selector: "dd" })).toBeInTheDocument();
  });

  it("renders the captured rows once when the summary already has the block", () => {
    const { container } = render(<ConversationSummary summary="Motivo: No enciende. Datos capturados: texto viejo. Siguiente paso: coordinar." captured={{ name: "Ana", email: "ana@example.com" }} />);

    const outer = container.querySelector(".conversation-summary__segments") as HTMLElement;
    expect(within(outer).getAllByText("Datos capturados", { selector: "dt" })).toHaveLength(1);
    expect(within(outer).getAllByText("Nombre", { selector: "dt" })).toHaveLength(1);
    expect(within(outer).getAllByText("Ana", { selector: "dd" })).toHaveLength(1);
    expect(within(outer).queryByText("texto viejo")).not.toBeInTheDocument();
  });

  it.each([{}, null, { unknown: "No mostrar", name: "   " }])("leaves the previous markup untouched when the map is %s", (captured) => {
    const { container } = render(<ConversationSummary summary="Motivo: No enciende. Siguiente paso: coordinar." captured={captured as never} />);

    const outer = container.querySelector(".conversation-summary__segments") as HTMLElement;
    // No extra block, no empty title, no empty paragraph: the old markup survives verbatim.
    expect(outer.querySelectorAll(":scope > .conversation-summary__segment")).toHaveLength(2);
    expect(within(outer).queryByText("Datos capturados", { selector: "dt" })).not.toBeInTheDocument();
    expect(container.querySelector(".conversation-summary__fallback")).toBeNull();
    expect(container).toHaveTextContent("No enciende");
    expect(container).toHaveTextContent("coordinar");
  });
});

/** F2a (S5) removed the identity from the summary contract at its origin; the database still holds
 *  summaries written before that, so both shapes have to read the same on screen. */
describe("ConversationSummary summary shapes", () => {
  const LEGACY = [
    "Cliente: Marcela Fuentes (telefono +56911112222)",
    "Conversacion 101, turno 3",
    "Intencion: El calefón no enciende desde ayer.",
    "Clasificacion del caso: urgente",
    "Siguiente paso: coordinar visita",
  ].join("\n");
  const CURRENT = [
    "Conversacion 101, turno 3",
    "Intencion: El calefón no enciende desde ayer.",
    "Clasificacion del caso: urgente",
    "Siguiente paso: coordinar visita",
  ].join("\n");

  it.each([["pre-F2a", LEGACY], ["current", CURRENT]])(
    "segments the %s summary into labelled rows without the identity or a raw marker",
    (_shape, summary) => {
      const { container } = render(<ConversationSummary summary={summary} />);

      // The identity is `Datos del cliente`'s only job, in either shape.
      expect(container.textContent).not.toContain("Marcela");
      expect(container.textContent).not.toContain("+56911112222");
      expect(container.textContent).not.toMatch(/cliente\s*:/iu);
      // Conversation and turn are metadata, not part of the report.
      expect(container.textContent).not.toMatch(/conversaci[oó]n\s+101/iu);
      // No raw marker reaches the screen: each label is a <dt>, never inline text.
      expect(container.textContent).not.toMatch(/intenci[oó]n\s*:/iu);
      const labels = [...container.querySelectorAll(".conversation-summary__label")].map((node) => node.textContent);
      expect(labels).toEqual(["Motivo", "Clasificación", "Siguiente paso"]);
      const values = [...container.querySelectorAll(".conversation-summary__value")].map((node) => node.textContent);
      expect(values).toEqual(["El calefón no enciende desde ayer", "urgente", "coordinar visita"]);
    },
  );

  it("drops the identity from a single-line legacy summary and keeps its fields", () => {
    const { container } = render(
      <ConversationSummary summary="Cliente: Marcela. Motivo: No enciende. Siguiente paso: coordinar." />,
    );

    expect(container.textContent).not.toContain("Marcela");
    const labels = [...container.querySelectorAll(".conversation-summary__label")].map((node) => node.textContent);
    expect(labels).toEqual(["Motivo", "Siguiente paso"]);
    expect(container).toHaveTextContent("No enciende");
    expect(container).toHaveTextContent("coordinar");
  });

  it("keeps leading prose while dropping the identity it may still carry", () => {
    const { container } = render(
      <ConversationSummary summary="Nota libre sin formato. Cliente: Marcela. Motivo: No enciende." />,
    );

    expect(container).toHaveTextContent("Nota libre sin formato");
    expect(container.textContent).not.toContain("Marcela");
  });
});
