// Mock for lucide-react icons
const React = require('react');

// Create a factory for mock icons
const createMockIcon = (name) => {
  const MockIcon = React.forwardRef((props, ref) => {
    return React.createElement('svg', {
      ref,
      'data-testid': `lucide-${name.toLowerCase()}`,
      'aria-label': name,
      ...props,
    });
  });
  MockIcon.displayName = `Lucide${name}`;
  return MockIcon;
};

// Export each icon individually
module.exports.Activity = createMockIcon('Activity');
module.exports.AlertTriangle = createMockIcon('AlertTriangle');
module.exports.ArrowRight = createMockIcon('ArrowRight');
module.exports.BookMarked = createMockIcon('BookMarked');
module.exports.Brain = createMockIcon('Brain');
module.exports.Check = createMockIcon('Check');
module.exports.ChevronDown = createMockIcon('ChevronDown');
module.exports.ChevronUp = createMockIcon('ChevronUp');
module.exports.Code = createMockIcon('Code');
module.exports.ExternalLink = createMockIcon('ExternalLink');
module.exports.FileText = createMockIcon('FileText');
module.exports.Gem = createMockIcon('Gem');
module.exports.Globe = createMockIcon('Globe');
module.exports.Image = createMockIcon('Image');
module.exports.Info = createMockIcon('Info');
module.exports.Minus = createMockIcon('Minus');
module.exports.Play = createMockIcon('Play');
module.exports.Plus = createMockIcon('Plus');
module.exports.Quote = createMockIcon('Quote');
module.exports.Search = createMockIcon('Search');
module.exports.Sparkles = createMockIcon('Sparkles');
module.exports.Square = createMockIcon('Square');
module.exports.Star = createMockIcon('Star');
module.exports.TriangleAlert = createMockIcon('TriangleAlert');
module.exports.Wrench = createMockIcon('Wrench');
module.exports.X = createMockIcon('X');

// Additional icons used by viewport components
module.exports.AlertCircle = createMockIcon('AlertCircle');
module.exports.ChevronRight = createMockIcon('ChevronRight');
module.exports.Clock = createMockIcon('Clock');
module.exports.Database = createMockIcon('Database');
module.exports.Eye = createMockIcon('Eye');
module.exports.EyeOff = createMockIcon('EyeOff');
module.exports.Filter = createMockIcon('Filter');
module.exports.FolderOpen = createMockIcon('FolderOpen');
module.exports.Loader2 = createMockIcon('Loader2');
module.exports.Pause = createMockIcon('Pause');
module.exports.SkipBack = createMockIcon('SkipBack');
module.exports.SkipForward = createMockIcon('SkipForward');
module.exports.StickyNote = createMockIcon('StickyNote');
module.exports.Table2 = createMockIcon('Table2');
module.exports.Trash2 = createMockIcon('Trash2');
module.exports.Zap = createMockIcon('Zap');

// Iframe viewport icons
module.exports.RefreshCw = createMockIcon('RefreshCw');
module.exports.ShieldAlert = createMockIcon('ShieldAlert');

// Theme toggle icons
module.exports.Sun = createMockIcon('Sun');
module.exports.Moon = createMockIcon('Moon');
module.exports.Code2 = createMockIcon('Code2');

// Detail-view header and table sort icons
module.exports.ArrowLeft = createMockIcon('ArrowLeft');
module.exports.ArrowUp = createMockIcon('ArrowUp');
module.exports.ArrowDown = createMockIcon('ArrowDown');
module.exports.ArrowUpDown = createMockIcon('ArrowUpDown');
module.exports.Download = createMockIcon('Download');

// Skill activation icon
module.exports.BookOpen = createMockIcon('BookOpen');

// Platform-admin chrome and server registry
module.exports.Server = createMockIcon('Server');
module.exports.Shield = createMockIcon('Shield');
module.exports.TreePine = createMockIcon('TreePine');

// Documents viewport
module.exports.UploadCloud = createMockIcon('UploadCloud');

module.exports.RotateCcw = createMockIcon('RotateCcw');
module.exports.ScrollText = createMockIcon('ScrollText');
