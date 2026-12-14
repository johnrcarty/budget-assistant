import { useId, useLayoutEffect, useRef, useState } from "react";
import { ArrowLeftRight } from "lucide-react";
import { money, colors } from "../lib/format.js";
import { Empty } from "./ui.jsx";

function ribbon(x0, y0, x1, y1, height) {
  const mid = (x0 + x1) / 2;
  return `M${x0} ${y0} C${mid} ${y0},${mid} ${y1},${x1} ${y1} V${y1 + height} C${mid} ${y1 + height},${mid} ${y0 + height},${x0} ${y0 + height} Z`;
}

export default function Sankey({
  income,
  groups,
  spent = false,
  actual = false,
}) {
  const plot = useRef(null);
  const [width, setWidth] = useState(320);
  const gradient = useId();
  const branches = groups
    .map((group, i) => ({
      name: group.name,
      value: Math.max(0, spent ? group.spent_cents : group.planned_cents),
      color: group.color || colors[i % colors.length],
    }))
    .filter((group) => group.value > 0);
  const allocated = branches.reduce((sum, group) => sum + group.value, 0);
  const left = Math.max(0, income - allocated);
  const unfunded = Math.max(0, allocated - Math.max(0, income));
  if (left > 0)
    branches.push({
      name: spent ? "Not yet spent" : "Unassigned",
      value: left,
      color: "#d4d1c5",
    });

  const hasBranches = branches.length > 0;
  useLayoutEffect(() => {
    if (!hasBranches) return;
    const element = plot.current;
    const resize = () => setWidth(Math.max(1, element.clientWidth));
    resize();
    const observer = new ResizeObserver(resize);
    observer.observe(element);
    return () => observer.disconnect();
  }, [hasBranches]);

  if (!hasBranches)
    return (
      <Empty
        title={actual ? "No cash flow in this range" : "A picture of your plan"}
        description={
          actual
            ? "Try a different date range or budget."
            : "Add income and budget items to see your money find its way home."
        }
        icon={ArrowLeftRight}
      />
    );

  const total = Math.max(income, allocated);
  const start = 5;
  const bar = 8;
  const height = Math.min(308, Math.max(164, 85 + branches.length * 23));
  const gap = Math.min(5, height / branches.length / 5);
  const available = height - gap * (branches.length - 1);
  const minSlot = Math.min(28, (available * 0.48) / branches.length);
  const ribbonHeight = available - minSlot * branches.length;
  const x0 = 1;
  const x1 = Math.round(width * 0.32);
  const x2 = Math.round(width * 0.61);
  const scale = ribbonHeight / total;
  const incomeY = start + unfunded * scale;
  let sy = start + (height - ribbonHeight) / 2;
  const hubY = sy;
  let top = start;
  const nodes = branches.map((group) => {
    const h = group.value * scale;
    const slot = minSlot + h;
    const center = top + slot / 2;
    const node = {
      ...group,
      h,
      center,
      y: center - h / 2,
      sy,
      showLabel: slot >= 26,
    };
    top += slot + gap;
    sy += h;
    return node;
  });
  const flowLabel = spent ? "Activity" : "Your plan";
  const outLabel = spent ? "Spending" : "Purpose";

  return (
    <div className="sankey-container">
      <div className="sankey-columns" aria-hidden="true">
        <div>
          Income<strong>{money(income)}</strong>
        </div>
        <div>
          {flowLabel}
          <strong>{money(allocated)}</strong>
        </div>
        <div>{outLabel}</div>
      </div>
      <div ref={plot} className="sankey-plot">
        <svg
          viewBox={`0 0 ${width} ${height + start * 2}`}
          role="img"
          aria-label={`Cash flow: ${money(income)} ${actual ? "received" : "expected income"}, ${money(allocated)} ${spent ? "spent" : "planned"}, ${money(left)} remaining${unfunded ? `, ${money(unfunded)} ${actual ? "above income" : "unfunded"}` : ""}. See the category breakdown for exact amounts.`}
        >
          <defs>
            <linearGradient id={gradient}>
              <stop stopColor="#334b3e" stopOpacity=".36" />
              <stop offset="1" stopColor="#647956" stopOpacity=".65" />
            </linearGradient>
          </defs>
          {income > 0 && (
            <>
              <path
                d={ribbon(
                  x0 + bar,
                  incomeY,
                  x1,
                  hubY + unfunded * scale,
                  income * scale,
                )}
                fill={`url(#${gradient})`}
              />
              <rect
                x={x0}
                y={incomeY}
                width={bar}
                height={income * scale}
                rx="3"
                fill="#334b3e"
              />
            </>
          )}
          {unfunded > 0 && (
            <>
              <path
                d={ribbon(x0 + bar, start, x1, hubY, unfunded * scale)}
                fill="#bf7154"
                fillOpacity=".36"
              />
              <rect
                x={x0}
                y={start}
                width={bar}
                height={unfunded * scale}
                rx="3"
                fill="#bf7154"
              >
                <title>
                  {money(unfunded)} {actual ? "above income" : "unfunded"}
                </title>
              </rect>
            </>
          )}
          <rect
            x={x1}
            y={hubY}
            width={bar}
            height={ribbonHeight}
            rx="3"
            fill="#334b3e"
          />
          {nodes.map((node, i) => (
            <g key={i}>
              <title>{`${node.name}: ${money(node.value)}`}</title>
              <path
                d={ribbon(x1 + bar, node.sy, x2, node.y, node.h)}
                fill={node.color}
                fillOpacity=".53"
              />
              <rect
                x={x2}
                y={node.y}
                width={bar}
                height={node.h}
                rx="3"
                fill={node.color}
              />
              {node.showLabel && (
                <foreignObject
                  x={x2 + bar + 5}
                  y={node.center - 13}
                  width={Math.max(0, width - x2 - bar - 5)}
                  height="26"
                >
                  <div className="sankey-node-label">
                    <span>{node.name}</span>
                    <span>{money(node.value)}</span>
                  </div>
                </foreignObject>
              )}
            </g>
          ))}
        </svg>
      </div>
      <details className="sankey-breakdown" key={flowLabel}>
        <summary>Category breakdown</summary>
        <dl>
          {unfunded > 0 && (
            <div>
              <dt>{actual ? "Spending above income" : "Unfunded"}</dt>
              <dd>{money(unfunded)}</dd>
            </div>
          )}
          {branches.map((branch, i) => (
            <div key={i}>
              <dt>{branch.name}</dt>
              <dd>{money(branch.value)}</dd>
            </div>
          ))}
        </dl>
      </details>
    </div>
  );
}
