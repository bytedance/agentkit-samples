// 按 Arco 2.66.15 官方 MIT 语言包保留本页面使用的组件词条。
// 来源：@arco-design/web-react/es/locale/{en-US,zh-CN}.js。
const monthNames = ["January", "February", "March", "April", "May", "June",
  "July", "August", "September", "October", "November", "December"];
const chineseMonths = ["一月", "二月", "三月", "四月", "五月", "六月",
  "七月", "八月", "九月", "十月", "十一月", "十二月"];
const weekNames = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"];
const map = (keys, values) => Object.fromEntries(keys.map((key, index) => [key, values[index]]));
export function arcoLocale(language) {
  const en = language === "en";
  const Calendar = {
    formatYear: en ? "YYYY" : "YYYY 年", formatMonth: en ? "MMM YYYY" : "YYYY 年 MM 月",
    monthBeforeYear: en, monthFormat: en ? "MMM" : "M月", yearFormat: en ? "YYYY" : "YYYY年",
    today: en ? "Today" : "今天",
    view: en ? {month: "Month", year: "Year", week: "Week", day: "Day"} :
      {month: "月", year: "年", week: "周", day: "日"},
    month: {long: map(monthNames, en ? monthNames : chineseMonths),
      short: map(monthNames, en ? ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
        "Jul", "Aug", "Sept", "Oct", "Nov", "Dec"] : chineseMonths)},
    week: {
      long: {self: en ? "Week" : "周", ...map(weekNames, en ?
        ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"] :
        ["周一", "周二", "周三", "周四", "周五", "周六", "周日"])},
      short: {self: en ? "Week" : "周", ...map(weekNames, en ?
        ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"] : ["一", "二", "三", "四", "五", "六", "日"])},
    },
  };
  return {
    locale: en ? "en-US" : "zh-CN", dayjsLocale: en ? "en" : "zh-cn", Calendar,
    DatePicker: {Calendar,
      placeholder: en ? {date: "Select date", week: "Select week", month: "Select month",
        year: "Select year", quarter: "Select quarter"} :
        {date: "请选择日期", week: "请选择周", month: "请选择月份", year: "请选择年份", quarter: "请选择季度"},
      selectTime: en ? "Select time" : "选择时间", selectDate: en ? "Select Date" : "选择日期",
      today: en ? "Today" : "今天", now: en ? "Now" : "此刻", ok: en ? "OK" : "确定"},
    TimePicker: {ok: en ? "OK" : "确定", placeholder: en ? "Select time" : "请选择时间",
      placeholders: en ? ["Start time", "End time"] : ["开始时间", "结束时间"], now: en ? "Now" : "此刻"},
    Upload: en ? {start: "Start", cancel: "Cancel", delete: "Delete", reupload: "Click to retry",
      upload: "Upload", preview: "Preview", drag: "Click or drag file to this area to upload",
      dragHover: "Release to upload", error: "Upload Error"} :
      {start: "开始", cancel: "取消", delete: "删除", reupload: "点击重试", upload: "点击上传",
        preview: "预览", drag: "点击或拖拽文件到此处上传", dragHover: "释放文件并开始上传", error: "上传失败"},
    Table: en ? {okText: "OK", resetText: "Reset", sortAscend: "Click to sort ascending",
      sortDescend: "Click to sort descending", cancelSort: "Click to cancel sorting"} :
      {okText: "确定", resetText: "重置", sortAscend: "点击升序", sortDescend: "点击降序", cancelSort: "取消排序"},
    Empty: {noData: en ? "No data" : "暂无数据"},
  };
}
