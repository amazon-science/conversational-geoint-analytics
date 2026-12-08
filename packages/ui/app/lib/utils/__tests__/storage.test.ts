/**
 * Tests for localStorage utility functions
 */

import {
  clearActiveLeaf,
  persistActiveLeaf,
  persistToLocalStorage,
  restoreActiveLeaf,
  restoreFromLocalStorage,
} from '../storage';

// Mock localStorage
const createLocalStorageMock = () => {
  let store: Record<string, string> = {};

  const getItemImpl = (key: string) => store[key] || null;
  const setItemImpl = (key: string, value: string) => {
    store[key] = value;
  };
  const removeItemImpl = (key: string) => {
    delete store[key];
  };
  const clearImpl = () => {
    store = {};
  };

  return {
    getItem: jest.fn(getItemImpl),
    setItem: jest.fn(setItemImpl),
    removeItem: jest.fn(removeItemImpl),
    clear: jest.fn(clearImpl),
    // Store implementations separately for reset
    _getItemImpl: getItemImpl,
    _setItemImpl: setItemImpl,
    _removeItemImpl: removeItemImpl,
  };
};

const localStorageMock = createLocalStorageMock();

Object.defineProperty(window, 'localStorage', {
  value: localStorageMock,
  writable: true,
});

describe('persistToLocalStorage', () => {
  beforeEach(() => {
    localStorageMock.clear();
    jest.clearAllMocks();

    // Reset mock implementations to default behavior
    (localStorage.setItem as jest.Mock).mockImplementation(
      localStorageMock._setItemImpl,
    );
    (localStorage.getItem as jest.Mock).mockImplementation(
      localStorageMock._getItemImpl,
    );
    (localStorage.removeItem as jest.Mock).mockImplementation(
      localStorageMock._removeItemImpl,
    );
  });

  it('should persist simple objects', () => {
    const data = { foo: 'bar', count: 42 };

    persistToLocalStorage('test-key', data);

    expect(localStorage.setItem).toHaveBeenCalledWith(
      'test-key',
      JSON.stringify(data),
    );
  });

  it('should persist Set instances', () => {
    const data = new Set(['a', 'b', 'c']);

    persistToLocalStorage('test-set', data);

    expect(localStorage.setItem).toHaveBeenCalledWith(
      'test-set',
      JSON.stringify(['a', 'b', 'c']),
    );
  });

  it('should persist arrays', () => {
    const data = [1, 2, 3, 4];

    persistToLocalStorage('test-array', data);

    expect(localStorage.setItem).toHaveBeenCalledWith(
      'test-array',
      JSON.stringify(data),
    );
  });

  it('should persist strings', () => {
    const data = 'simple string';

    persistToLocalStorage('test-string', data);

    expect(localStorage.setItem).toHaveBeenCalledWith(
      'test-string',
      JSON.stringify(data),
    );
  });

  it('should persist numbers', () => {
    const data = 42;

    persistToLocalStorage('test-number', data);

    expect(localStorage.setItem).toHaveBeenCalledWith(
      'test-number',
      JSON.stringify(data),
    );
  });

  it('should handle QuotaExceededError', () => {
    // Mock setItem to throw QuotaExceededError
    const quotaError = Object.create(DOMException.prototype, {
      name: { value: 'QuotaExceededError' },
      message: { value: 'QuotaExceededError' },
    });

    (localStorage.setItem as jest.Mock)
      .mockImplementationOnce(() => {
        throw quotaError;
      })
      .mockImplementationOnce(() => {}); // Second call succeeds

    const consoleSpy = jest.spyOn(console, 'warn').mockImplementation();
    const data = { test: 'data' };

    persistToLocalStorage('test-key', data);

    // Should log warning
    expect(consoleSpy).toHaveBeenCalledWith(
      'localStorage quota exceeded, clearing old resume data',
    );

    // Should remove old keys
    expect(localStorage.removeItem).toHaveBeenCalledWith('lastEventSequence');
    expect(localStorage.removeItem).toHaveBeenCalledWith('activeGenerations');
    expect(localStorage.removeItem).toHaveBeenCalledWith(
      'activeGenerationChats',
    );

    // Should retry setItem
    expect(localStorage.setItem).toHaveBeenCalledTimes(2);

    consoleSpy.mockRestore();
  });

  it('should handle non-DOMException errors', () => {
    (localStorage.setItem as jest.Mock).mockImplementationOnce(() => {
      throw new Error('Some other error');
    });

    const consoleSpy = jest.spyOn(console, 'error').mockImplementation();
    const data = { test: 'data' };

    persistToLocalStorage('test-key', data);

    // Should log error
    expect(consoleSpy).toHaveBeenCalled();

    consoleSpy.mockRestore();
  });

  it('should handle cleanup failure gracefully', () => {
    const quotaError = Object.create(DOMException.prototype, {
      name: { value: 'QuotaExceededError' },
      message: { value: 'QuotaExceededError' },
    });

    (localStorage.setItem as jest.Mock).mockImplementation(() => {
      throw quotaError;
    });

    (localStorage.removeItem as jest.Mock).mockImplementation(() => {
      throw new Error('Cleanup failed');
    });

    const consoleSpy = jest.spyOn(console, 'error').mockImplementation();
    const data = { test: 'data' };

    // Should not throw
    expect(() => persistToLocalStorage('test-key', data)).not.toThrow();

    consoleSpy.mockRestore();
  });

  it('should handle errors gracefully', () => {
    (localStorage.setItem as jest.Mock).mockImplementationOnce(() => {
      throw new Error('Storage unavailable');
    });

    const consoleSpy = jest.spyOn(console, 'error').mockImplementation();
    const data = { test: 'data' };

    // Should not throw
    expect(() => persistToLocalStorage('test-key', data)).not.toThrow();

    expect(consoleSpy).toHaveBeenCalled();
    consoleSpy.mockRestore();
  });
});

describe('restoreFromLocalStorage', () => {
  beforeEach(() => {
    localStorageMock.clear();
    jest.clearAllMocks();

    // Reset mock implementations to default behavior
    (localStorage.setItem as jest.Mock).mockImplementation(
      localStorageMock._setItemImpl,
    );
    (localStorage.getItem as jest.Mock).mockImplementation(
      localStorageMock._getItemImpl,
    );
    (localStorage.removeItem as jest.Mock).mockImplementation(
      localStorageMock._removeItemImpl,
    );
  });

  it('should restore simple objects', () => {
    const data = { foo: 'bar', count: 42 };
    localStorage.setItem('test-key', JSON.stringify(data));

    const result = restoreFromLocalStorage('test-key', {});

    expect(result).toEqual(data);
  });

  it('should restore Set instances', () => {
    const data = ['a', 'b', 'c'];
    localStorage.setItem('test-set', JSON.stringify(data));

    const result = restoreFromLocalStorage('test-set', new Set<string>());

    expect(result).toEqual(new Set(['a', 'b', 'c']));
    expect(result).toBeInstanceOf(Set);
  });

  it('should restore arrays', () => {
    const data = [1, 2, 3, 4];
    localStorage.setItem('test-array', JSON.stringify(data));

    const result = restoreFromLocalStorage('test-array', []);

    expect(result).toEqual(data);
  });

  it('should return default value if key does not exist', () => {
    const defaultValue = { default: true };

    const result = restoreFromLocalStorage('nonexistent', defaultValue);

    expect(result).toBe(defaultValue);
  });

  it('should return default value on parse error', () => {
    localStorage.setItem('bad-json', 'not valid json{]');

    const consoleSpy = jest.spyOn(console, 'error').mockImplementation();
    const defaultValue = { default: true };

    const result = restoreFromLocalStorage('bad-json', defaultValue);

    expect(result).toBe(defaultValue);
    expect(consoleSpy).toHaveBeenCalled();

    consoleSpy.mockRestore();
  });

  it('should handle empty string value', () => {
    localStorage.setItem('empty', '');

    const result = restoreFromLocalStorage('empty', { default: true });

    // Empty string means no value, should return default
    expect(result).toEqual({ default: true });
  });

  it('should handle localStorage access errors', () => {
    (localStorage.getItem as jest.Mock).mockImplementationOnce(() => {
      throw new Error('Storage unavailable');
    });

    const consoleSpy = jest.spyOn(console, 'error').mockImplementation();
    const defaultValue = { default: true };

    const result = restoreFromLocalStorage('test-key', defaultValue);

    // Should return default value on error
    expect(result).toBe(defaultValue);
    expect(consoleSpy).toHaveBeenCalled();

    consoleSpy.mockRestore();
  });

  it('should handle null localStorage value', () => {
    (localStorage.getItem as jest.Mock).mockReturnValueOnce(null);

    const defaultValue = { default: true };
    const result = restoreFromLocalStorage('test-key', defaultValue);

    expect(result).toBe(defaultValue);
  });

  it('should restore complex nested objects', () => {
    const data = {
      users: [
        { id: 1, name: 'Alice' },
        { id: 2, name: 'Bob' },
      ],
      metadata: {
        count: 2,
        timestamp: '2025-01-01T00:00:00Z',
      },
    };
    localStorage.setItem('complex', JSON.stringify(data));

    const result = restoreFromLocalStorage('complex', {});

    expect(result).toEqual(data);
  });
});

describe('active leaf persistence (#490)', () => {
  beforeEach(() => {
    localStorageMock.clear();
    jest.clearAllMocks();

    (localStorage.setItem as jest.Mock).mockImplementation(
      localStorageMock._setItemImpl,
    );
    (localStorage.getItem as jest.Mock).mockImplementation(
      localStorageMock._getItemImpl,
    );
    (localStorage.removeItem as jest.Mock).mockImplementation(
      localStorageMock._removeItemImpl,
    );
  });

  it('persists and restores a leaf scoped per chat', () => {
    persistActiveLeaf('chat-a', 'msg-1');
    persistActiveLeaf('chat-b', 'msg-2');

    expect(restoreActiveLeaf('chat-a')).toBe('msg-1');
    expect(restoreActiveLeaf('chat-b')).toBe('msg-2');
  });

  it('returns null when no leaf is stored', () => {
    expect(restoreActiveLeaf('chat-unknown')).toBeNull();
  });

  it('clears a stored leaf when passed null', () => {
    persistActiveLeaf('chat-a', 'msg-1');
    persistActiveLeaf('chat-a', null);

    expect(restoreActiveLeaf('chat-a')).toBeNull();
  });

  it('clearActiveLeaf removes the stored leaf', () => {
    persistActiveLeaf('chat-a', 'msg-1');
    clearActiveLeaf('chat-a');

    expect(restoreActiveLeaf('chat-a')).toBeNull();
  });

  it('ignores empty chat ids without throwing', () => {
    expect(() => persistActiveLeaf('', 'msg-1')).not.toThrow();
    expect(restoreActiveLeaf('')).toBeNull();
  });
});
