// A stand-in for a model server (the chat interface of OpenAI): it keeps every request it is
// sent, so that a test can read what really went to the language model. The first answer
// of a question asks for everything on the page, the second one says "Fine.". A question with
// "call:<tool> <arguments>" in it asks for that tool instead.
//   GET /sent?about=<text>   the requests that contain this text
import { createServer } from "node:http";

const sent = [];
/** The tool the question asks for by name, else a look at the whole page. */
function wanted(messages) {
  const question = String(messages.findLast((m) => m.role === "user")?.content ?? "");
  const asked = question.match(/call:(\w+) (\{[^\n]*\})/);
  return asked ? { name: asked[1], arguments: asked[2] } : { name: "page_describe", arguments: '{"id":"page"}' };
}

const json = (res, body) => { res.setHeader("content-type", "application/json"); res.end(JSON.stringify(body)); };

createServer((req, res) => {
  const url = new URL(req.url, "http://model");
  if (url.pathname === "/sent") return json(res, sent.filter((body) => body.includes(url.searchParams.get("about"))));
  if (req.method !== "POST") return json(res, { data: [{ id: "stand-in" }] });
  let body = "";
  req.on("data", (part) => { body += part; });
  req.on("end", () => {
    sent.push(body);
    const { messages } = JSON.parse(body);
    const looked = messages.some((m) => m.role === "tool");
    const message = looked ? { role: "assistant", content: "Fine." }
      : { role: "assistant", content: "", tool_calls: [{ id: "c1", type: "function", function: wanted(messages) }] };
    json(res, { model: "stand-in", choices: [{ message, finish_reason: "stop" }] });
  });
}).listen(Number(process.argv[2]), "127.0.0.1");
