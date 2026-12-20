import base from "./playwright.config";
export default { ...base, webServer: (base.webServer as any[]).filter((s) => !/online-demo/.test(s.command)) };
