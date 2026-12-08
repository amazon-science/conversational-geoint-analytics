module.exports = {
  randomUUID: () => 'mock-uuid-' + Math.random().toString(36).substr(2, 9),
  getRandomValues: (arr) => {
    for (let i = 0; i < arr.length; i++) {
      arr[i] = Math.floor(Math.random() * 256);
    }
    return arr;
  },
  subtle: {
    digest: async () => new ArrayBuffer(32),
  },
};
