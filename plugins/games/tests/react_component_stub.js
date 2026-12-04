// jsx_render_harness's plain-object React has no Component: games.jsx
// declares class components (its error boundaries) at load time.
React.Component = class { constructor(props) { this.props = props; this.state = {}; } setState() {} };
