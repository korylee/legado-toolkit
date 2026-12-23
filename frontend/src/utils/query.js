/** 查询串构造：空值不进串（后端把空串当作「不筛」），数组按重复键展开（筛选的 tag/result 是多值）。 */
export function toQuery(params = {}) {
  const q = new URLSearchParams();
  Object.entries(params || {}).forEach(([k, v]) => {
    if (Array.isArray(v)) {
      v.forEach((item) => {
        if (item !== undefined && item !== null && item !== "") q.append(k, item);
      });
    } else if (v !== undefined && v !== null && v !== "") {
      q.append(k, v);
    }
  });
  return q.toString();
}
