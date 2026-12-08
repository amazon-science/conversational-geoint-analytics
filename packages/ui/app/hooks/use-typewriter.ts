import { useState, useEffect, useRef } from "react";

interface UseTypewriterOptions {
  title: string;
  deletionSpeed?: number;
  typingSpeed?: number;
  pauseBetween?: number;
  onAnimationComplete?: () => void;
}

interface UseTypewriterResult {
  displayedText: string;
  isAnimating: boolean;
}

/**
 * Typewriter animation hook: deletes old text char-by-char, then types new text.
 *
 * This is a leaf hook — it owns a single useEffect for timeout-based animation.
 */
export function useTypewriter({
  title,
  deletionSpeed = 50,
  typingSpeed = 80,
  pauseBetween = 200,
  onAnimationComplete,
}: UseTypewriterOptions): UseTypewriterResult {
  const [displayedText, setDisplayedText] = useState(title);
  const [isAnimating, setIsAnimating] = useState(false);
  const timeoutRef = useRef<NodeJS.Timeout | null>(null);
  const previousTitleRef = useRef(title);

  useEffect(() => {
    if (title === previousTitleRef.current) {
      return;
    }

    if (timeoutRef.current) {
      clearTimeout(timeoutRef.current);
    }


    setIsAnimating(true);

    const oldTitle = previousTitleRef.current;
    const newTitle = title;

    // Phase 1: Delete characters from the old title (from end to start)
    const deleteChars = (currentText: string, charIndex: number) => {
      if (charIndex < 0) {
        // Deletion complete, pause then start typing
        timeoutRef.current = setTimeout(() => {
          typeChars("", 0);
        }, pauseBetween);
        return;
      }

      const newText = currentText.slice(0, charIndex);
      setDisplayedText(newText);

      timeoutRef.current = setTimeout(() => {
        deleteChars(newText, charIndex - 1);
      }, deletionSpeed);
    };

    // Phase 2: Type characters of the new title (from start to end)
    const typeChars = (currentText: string, charIndex: number) => {
      if (charIndex >= newTitle.length) {
        setIsAnimating(false);
        previousTitleRef.current = newTitle;
        onAnimationComplete?.();
        return;
      }

      const newText = newTitle.slice(0, charIndex + 1);
      setDisplayedText(newText);

      timeoutRef.current = setTimeout(() => {
        typeChars(newText, charIndex + 1);
      }, typingSpeed);
    };

    deleteChars(oldTitle, oldTitle.length - 1);

    return () => {
      if (timeoutRef.current) {
        clearTimeout(timeoutRef.current);
      }
    };
  }, [title, deletionSpeed, typingSpeed, pauseBetween, onAnimationComplete]);

  return { displayedText, isAnimating };
}
