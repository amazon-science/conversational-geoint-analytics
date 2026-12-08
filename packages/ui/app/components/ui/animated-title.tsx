'use client';

import React from 'react';
import { useTypewriter } from '@/hooks/use-typewriter';

interface AnimatedTitleProps {
  title: string;
  className?: string;
  deletionSpeed?: number; // ms per character deletion
  typingSpeed?: number; // ms per character typing
  pauseBetween?: number; // ms pause between deletion and typing
  onAnimationComplete?: () => void;
}

export const AnimatedTitle: React.FC<AnimatedTitleProps> = ({
  title,
  className = '',
  deletionSpeed = 50,
  typingSpeed = 80,
  pauseBetween = 200,
  onAnimationComplete,
}) => {
  const { displayedText, isAnimating } = useTypewriter({
    title,
    deletionSpeed,
    typingSpeed,
    pauseBetween,
    onAnimationComplete,
  });

  return (
    <span className={className}>
      {displayedText}
      {isAnimating && <span className="animate-pulse opacity-70 ml-1">|</span>}
    </span>
  );
};

export default AnimatedTitle;
