/**
 * Seeded PRNG (xoshiro128**) for reproducible fuzz runs.
 * Given the same seed, produces the same action sequence.
 */
export class SeededRng {
  private state: [number, number, number, number];

  constructor(seed: number) {
    let s = seed | 0;
    this.state = [
      this.splitmix32(s++),
      this.splitmix32(s++),
      this.splitmix32(s++),
      this.splitmix32(s++),
    ];
  }

  private splitmix32(a: number): number {
    a |= 0;
    a = (a + 0x9e3779b9) | 0;
    let t = a ^ (a >>> 16);
    t = Math.imul(t, 0x21f0aaad);
    t = t ^ (t >>> 15);
    t = Math.imul(t, 0x735a2d97);
    t = t ^ (t >>> 15);
    return t >>> 0;
  }

  next(): number {
    const [s0, s1, s2, s3] = this.state;
    const result = Math.imul(s1 * 5, 7) >>> 0;
    const t = s1 << 9;

    this.state[2] ^= s0;
    this.state[3] ^= s1;
    this.state[1] ^= s2;
    this.state[0] ^= s3;
    this.state[2] ^= t;
    this.state[3] = ((this.state[3] << 11) | (this.state[3] >>> 21)) >>> 0;

    return result / 0x100000000;
  }

  int(min: number, max: number): number {
    return Math.floor(this.next() * (max - min + 1)) + min;
  }

  pick<T>(arr: T[]): T {
    return arr[this.int(0, arr.length - 1)];
  }

  bool(probability = 0.5): boolean {
    return this.next() < probability;
  }
}
