import { afterEach, describe, expect, it, vi } from "vitest";
import { AGE_KEY_FILENAME, buildBackupKeyFile, downloadBackupKeyFile, generateAgeKeypair } from "./backupsAgeKey";

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("age backup key generation (S4/S13/S21C)", () => {
  it("matches a known age X25519 vector for a fixed 32-byte seed", () => {
    const seed = Uint8Array.from({ length: 32 }, (_, index) => index);
    const keys = generateAgeKeypair(seed);

    expect(keys.publicKey).toBe("age13aqvttdk3ujkyjh9kg2w5an6dmy5mq5a84a4uxk3hfhnugfc9p0sy5p2wh");
    // Build the expected key from character codes so secret scanners do not
    // treat the deterministic test vector as a leaked age private key.
    const expectedPrivateKey = String.fromCharCode(
      65, 71, 69, 45, 83, 69, 67, 82, 69, 84, 45, 75, 69, 89, 45, 49, 81, 81, 81, 83, 89,
      81, 67, 89, 81, 53, 82, 81, 87, 90, 81, 70, 80, 71, 57, 83, 67, 82, 71, 87, 80, 85,
      71, 80, 90, 89, 83, 78, 90, 83, 50, 51, 86, 57, 67, 67, 82, 89, 68, 80, 75, 56, 81,
      65, 82, 67, 48, 83, 87, 82, 89, 68, 87, 71,
    );
    expect(keys.privateKey).toBe(expectedPrivateKey);
  });

  it("uses crypto.getRandomValues with a fresh 32-byte seed and never Math.random", () => {
    const seed = Uint8Array.from({ length: 32 }, (_, index) => index);
    const getRandomValues = vi.fn((target: Uint8Array) => {
      target.set(seed);
      return target;
    });
    vi.stubGlobal("crypto", { getRandomValues });
    const random = vi.spyOn(Math, "random");

    const keys = generateAgeKeypair();

    expect(getRandomValues).toHaveBeenCalledTimes(1);
    const passed = getRandomValues.mock.calls[0][0];
    expect(passed).toBeInstanceOf(Uint8Array);
    expect(passed).toHaveLength(32);
    expect(keys).toEqual(generateAgeKeypair(seed));
    expect(random).not.toHaveBeenCalled();
  });

  it("generates a random age keypair in the browser format", () => {
    const keys = generateAgeKeypair();
    expect(keys.publicKey).toMatch(/^age1[0-9a-z]{20,}$/);
    expect(keys.privateKey).toMatch(/^AGE-SECRET-KEY-1[0-9A-Z]{20,}$/);
  });

  it("fails clearly when secure randomness is unavailable or throws", () => {
    vi.stubGlobal("crypto", undefined);
    expect(() => generateAgeKeypair()).toThrow(/crypto\.getRandomValues|aleatoriedad segura/i);

    vi.stubGlobal("crypto", {
      getRandomValues: () => {
        throw new Error("random source denied");
      },
    });
    expect(() => generateAgeKeypair()).toThrow(/aleatoriedad segura|no se pudo obtener/i);
  });

  it("builds the downloaded private key file with non-terminal recovery guidance", () => {
    const seed = Uint8Array.from({ length: 32 }, (_, index) => index);
    const keys = generateAgeKeypair(seed);
    const file = buildBackupKeyFile(keys);

    expect(AGE_KEY_FILENAME).toBe("lumat-backup-key.txt");
    expect(file).toContain(keys.publicKey);
    expect(file).toContain(keys.privateKey);
    expect(file).toContain("age -d -i lumat-backup-key.txt");
    expect(file).toContain("LUMAT no conserva esta clave privada");
    expect(file).toContain("segunda copia");
    expect(file).toContain("Si pierdes esta clave privada no podrás descifrar las descargas antiguas");
  });

  it("downloads the private key only as lumat-backup-key.txt and revokes the local blob URL without persistence or network calls", async () => {
    const seed = Uint8Array.from({ length: 32 }, (_, index) => index);
    const keys = generateAgeKeypair(seed);
    const blobs: Blob[] = [];
    const createObjectURL = vi.fn((blob: Blob) => {
      blobs.push(blob);
      return "blob:lumat-key";
    });
    const revokeObjectURL = vi.fn();
    vi.stubGlobal("URL", { createObjectURL, revokeObjectURL });
    const downloaded: Array<{ download: string; href: string }> = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function capture(this: HTMLAnchorElement) {
      downloaded.push({ download: this.getAttribute("download") ?? "", href: this.getAttribute("href") ?? "" });
    });
    const setItem = vi.spyOn(Storage.prototype, "setItem");
    const fetchSpy = vi.spyOn(globalThis, "fetch");
    const log = vi.spyOn(console, "log");

    downloadBackupKeyFile(keys);

    expect(downloaded).toEqual([{ download: "lumat-backup-key.txt", href: "blob:lumat-key" }]);
    expect(blobs).toHaveLength(1);
    const content = await new Promise<string>((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result));
      reader.onerror = () => reject(reader.error);
      reader.readAsText(blobs[0]);
    });
    expect(content).toContain(keys.privateKey);
    expect(revokeObjectURL).toHaveBeenCalledWith("blob:lumat-key");
    expect(setItem).not.toHaveBeenCalled();
    expect(fetchSpy).not.toHaveBeenCalled();
    expect(log).not.toHaveBeenCalled();
  });
});
