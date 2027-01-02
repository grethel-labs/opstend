import { useQuery } from "@tanstack/react-query";
export const useNodes = () => useQuery({ queryKey: ["nodes"], queryFn: () => fetch("/api").then((r) => r.ok) });
