type Opt = { port: number };
export function pick(o: Opt): number { return o.port ?? 18321; }
console.log("ts-strip ok:", pick({}));
