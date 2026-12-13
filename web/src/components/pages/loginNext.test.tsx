import { describe, expect, it } from "vitest";
import { loginNextPath, safeNextPath } from "../../app";

/**
 * The gate honours `next` (lumat-mcp T10, S10/A1).
 *
 * `GET /oauth/authorize` sends an unauthenticated browser to
 * `/panel/login?next=<the whole authorize request>`, so a gate that ignored it stranded
 * every connector flow on the panel home. The same parameter is the open-redirect surface,
 * which is why the guard — not the happy path — is what these cases pin: only a same-origin
 * absolute path is resumed, and everything else falls back to the panel home.
 */
describe("panel login resumes a same-origin `next` and refuses everything else", () => {
  it("resumes the authorize request the login gate was sent with", () => {
    const authorize =
      "/oauth/authorize?response_type=code&client_id=chatgpt&redirect_uri=https%3A%2F%2Fchatgpt.com%2Fconnector_platform_oauth_redirect&state=abc&code_challenge=xyz";
    const search = `?next=${encodeURIComponent(authorize)}`;

    expect(loginNextPath(search)).toBe(authorize);
  });

  it("keeps an absolute panel path, query and fragment included", () => {
    expect(safeNextPath("/panel/app/users?tab=active")).toBe("/panel/app/users?tab=active");
    expect(safeNextPath("/panel/app/kb#docs")).toBe("/panel/app/kb#docs");
  });

  it.each([
    ["https://evil.example/oauth/authorize", "an absolute URL is another origin"],
    ["//evil.example/oauth/authorize", "protocol-relative is another origin"],
    ["/\\evil.example/oauth/authorize", "the backslash variant is another origin"],
    ["javascript:alert(1)", "not an absolute path"],
    ["/panel/login?next=%2Foauth%2Fauthorize", "the login page itself would loop the gate"],
    ["", "empty"],
  ])("refuses %s (%s)", (raw) => {
    expect(safeNextPath(raw)).toBeNull();
  });

  it("falls back to the panel home when the gate carries no usable next", () => {
    expect(loginNextPath("")).toBeNull();
    expect(loginNextPath("?next=")).toBeNull();
    expect(loginNextPath("?other=1")).toBeNull();
    expect(loginNextPath("?next=https%3A%2F%2Fevil.example%2F")).toBeNull();
  });
});
