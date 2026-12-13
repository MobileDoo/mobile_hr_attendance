import inspect
from datetime import datetime, time, timedelta

import pytz

from odoo import _, api, fields, models

WINDOW = timedelta(minutes=15)  # the cron's interval: each shift start and end is looked at once


class MobileAttendanceReminder(models.AbstractModel):
    """Push "you have not checked in" / "did you forget to check out", from the working hours of the employee.

    Off until `mobile_hr_attendance.reminder_minutes` is set (minutes after the planned start, or end, of the shift).
    The working hours are the employee's calendar minus public holidays and approved time off, in the employee's time zone.
    """

    _name = 'mobile.attendance.reminder'
    _description = 'Mobile attendance reminders'

    @api.model
    def _cron_remind(self, now=None):
        value = self.env['ir.config_parameter'].sudo().get_param('mobile_hr_attendance.reminder_minutes') or ''
        if not value.isdigit() or not int(value):
            return
        grace = timedelta(minutes=int(value))
        now = pytz.utc.localize(now or fields.Datetime.now())
        employees = self.env['hr.employee'].sudo().search([
            ('user_id.active', '=', True), ('resource_calendar_id', '!=', False)])
        for calendar in employees.resource_calendar_id:
            group = employees.filtered(lambda employee: employee.resource_calendar_id == calendar)
            # A day each side covers "today" in any time zone.
            intervals = self._work_intervals(calendar, now - timedelta(days=1), now + timedelta(days=1),
                                             group.resource_id)
            for employee in group:
                tz = pytz.timezone(employee.tz or calendar.tz or 'UTC')
                today = now.astimezone(tz).date()
                shifts = sorted((start, stop) for start, stop, _records in intervals[employee.resource_id.id]
                                if start.astimezone(tz).date() == today)
                if not shifts:
                    continue  # a day off, a holiday, approved time off
                day_start = tz.localize(datetime.combine(today, time.min)).astimezone(pytz.utc).replace(tzinfo=None)
                first, last = shifts[0][0], shifts[-1][1]
                if first + grace <= now < first + grace + WINDOW:
                    if employee.attendance_state != 'checked_in' and not self.env['hr.attendance'].sudo().search_count([
                            ('employee_id', '=', employee.id), ('check_in', '>=', day_start)]):
                        self._remind(employee, 'attendance_in', today)
                # Still in from this day's shift (not an open check-in left from another day, and whatever Odoo 18+
                # computes as the current state, which only looks at check-ins up to the clock time).
                elif last + grace <= now < last + grace + WINDOW and self.env['hr.attendance'].sudo().search_count([
                        ('employee_id', '=', employee.id), ('check_in', '>=', day_start), ('check_out', '=', False)]):
                    self._remind(employee, 'attendance_out', today)

    @api.model
    def _work_intervals(self, calendar, start, end, resources):
        """Working intervals of `resources` by resource id. Odoo 20 groups the resources by time zone
        (`resources_per_tz`); 17-19 take them as they are."""
        if 'resources_per_tz' in inspect.signature(calendar._work_intervals_batch).parameters:
            return calendar._work_intervals_batch(start, end, resources_per_tz=resources._get_resources_per_tz())
        return calendar._work_intervals_batch(start, end, resources=resources)

    @api.model
    def _remind(self, employee, kind, day):
        """Once per working day of the employee (`day`, in their time zone), whatever the cron did: a run that is late
        or catches up after midnight does not remind twice."""
        user = employee.user_id
        Message = self.env['mobile.push.message'].sudo()
        day = fields.Date.to_string(day)
        if Message.search_count([('user_id', '=', user.id), ('data', 'like', f'"{kind}"'), ('data', 'like', f'"{day}"')]):
            return
        title, body = self.with_context(lang=user.lang)._texts(kind)
        Message._enqueue(user, title, body, {'type': kind, 'day': day})

    @api.model
    def _texts(self, kind):
        if kind == 'attendance_in':
            return _('You have not checked in'), _('Your shift has started. Check in from the app.')
        return _('Did you forget to check out?'), _('Your shift is over. Check out from the app.')
