import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { NewCycleConfirmationDialog } from "./NewCycleConfirmationDialog";

describe("NewCycleConfirmationDialog", () => {
  it("shows the server message and the operation-specific confirmation action", () => {
    const onConfirm = vi.fn();
    render(
      <NewCycleConfirmationDialog
        open
        operation="appointment"
        serverMessage="El servicio está finalizado. Confirma el nuevo ciclo para agendar."
        customerName="Camila Soto"
        onCancel={vi.fn()}
        onConfirm={onConfirm}
      />,
    );

    const dialog = screen.getByRole("dialog", { name: "Iniciar nuevo ciclo de atención" });
    expect(dialog).toHaveAttribute("aria-modal", "true");
    expect(dialog).toHaveTextContent("El servicio está finalizado. Confirma el nuevo ciclo para agendar.");
    expect(within(dialog).getByText("Camila Soto")).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Cancelar" })).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: "Iniciar nuevo ciclo y agendar" }));
    expect(onConfirm).toHaveBeenCalledTimes(1);
  });

  it("falls back to state and operation copy when the server omits the message", () => {
    const { rerender } = render(
      <NewCycleConfirmationDialog open operation="case" customerState="postventa" onCancel={vi.fn()} onConfirm={vi.fn()} />,
    );
    expect(screen.getByRole("dialog", { name: "Iniciar nuevo ciclo de atención" })).toHaveTextContent(
      "Este cliente tiene su ciclo de atención postventa. Para crear un nuevo caso se iniciará un nuevo ciclo de atención. ¿Desea continuar?",
    );
    expect(screen.getByRole("button", { name: "Iniciar nuevo ciclo y crear caso" })).toBeInTheDocument();

    rerender(
      <NewCycleConfirmationDialog open operation="merge" customerState="finalizado" onCancel={vi.fn()} onConfirm={vi.fn()} />,
    );
    expect(screen.getByRole("dialog", { name: "Iniciar nuevo ciclo de atención" })).toHaveTextContent(
      "El cliente superviviente tiene su ciclo de atención finalizado y recibirá trabajo abierto. Para completar la fusión se iniciará un nuevo ciclo de atención. ¿Desea continuar?",
    );
    expect(screen.getByRole("button", { name: "Iniciar nuevo ciclo y fusionar" })).toBeInTheDocument();
  });

  it("renders the case_reopen label, fallback copy and case context", () => {
    const onConfirm = vi.fn();
    render(
      <NewCycleConfirmationDialog
        open
        operation="case_reopen"
        customerName="Marcela Fuentes"
        caseLabel="#1 · Gasfitería"
        customerState="postventa"
        onCancel={vi.fn()}
        onConfirm={onConfirm}
      />,
    );

    const dialog = screen.getByRole("dialog", { name: "Iniciar nuevo ciclo de atención" });
    expect(dialog).toHaveTextContent(
      "Este caso pertenece a un cliente postventa. Al reabrirlo, el cliente volverá a tener atención activa. Se conservará el historial del caso.",
    );
    expect(dialog).toHaveTextContent("Cliente: Marcela Fuentes");
    expect(dialog).toHaveTextContent("Caso: #1 · Gasfitería");
    expect(within(dialog).getByText("Marcela Fuentes")).toBeInTheDocument();
    expect(within(dialog).getByText("#1 · Gasfitería")).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Cancelar" })).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: "Reabrir caso y reactivar atención" }));
    expect(onConfirm).toHaveBeenCalledTimes(1);
  });

  it("lets the server message override the case_reopen fallback and stays blocked while busy", () => {
    const onCancel = vi.fn();
    render(
      <NewCycleConfirmationDialog
        open
        operation="case_reopen"
        serverMessage="El servidor pide confirmar la reapertura del caso."
        customerName="Marcela Fuentes"
        caseLabel="#2 · Reparación"
        customerState="finalizado"
        busy
        feedback={{ title: "No se pudo reabrir el caso", detail: "Reintenta." }}
        onCancel={onCancel}
        onConfirm={vi.fn()}
      />,
    );

    const dialog = screen.getByRole("dialog", { name: "Iniciar nuevo ciclo de atención" });
    expect(dialog).toHaveTextContent("El servidor pide confirmar la reapertura del caso.");
    expect(dialog).not.toHaveTextContent("Este caso pertenece a un cliente finalizado.");
    expect(within(dialog).getByText("#2 · Reparación")).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Cancelar" })).toBeDisabled();
    expect(within(dialog).getByRole("button", { name: "Iniciando nuevo ciclo…" })).toBeDisabled();
    expect(within(dialog).getByRole("alert")).toHaveTextContent("No se pudo reabrir el caso");
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancelar" }));
    expect(onCancel).not.toHaveBeenCalled();
  });

  it("disables actions and blocks closing while busy, and shows inline feedback", () => {
    const onCancel = vi.fn();
    const onConfirm = vi.fn();
    render(
      <NewCycleConfirmationDialog
        open
        operation="appointment"
        busy
        feedback={{ title: "No se pudo reintentar", detail: "Sin conexión" }}
        onCancel={onCancel}
        onConfirm={onConfirm}
      />,
    );

    const dialog = screen.getByRole("dialog", { name: "Iniciar nuevo ciclo de atención" });
    expect(within(dialog).getByRole("button", { name: "Cancelar" })).toBeDisabled();
    expect(within(dialog).getByRole("button", { name: "Iniciando nuevo ciclo…" })).toBeDisabled();
    expect(within(dialog).getByRole("alert")).toHaveTextContent("No se pudo reintentar");
    expect(within(dialog).getByRole("alert")).toHaveTextContent("Sin conexión");
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancelar" }));
    fireEvent(dialog, new Event("cancel", { cancelable: true }));
    expect(onCancel).not.toHaveBeenCalled();
    expect(onConfirm).not.toHaveBeenCalled();
  });
});
