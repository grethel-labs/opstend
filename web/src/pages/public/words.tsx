// A warning or an answer on these pages: seen as before, and readable through the index.
import { Text } from "../../elements";

export function Warning({ id, name, said, alert = false, testid }: { id: string; name: string; said: string; alert?: boolean; testid?: string }) {
  return (
    <Text id={id} name={name} value={said} data-testid={testid}>
      <div className="banner warn small" role={alert ? "alert" : undefined}>{said}</div>
    </Text>
  );
}
