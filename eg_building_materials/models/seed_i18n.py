from odoo import api, models

AR = 'ar_001'

# xml id of this module -> Arabic name
TRANSLATIONS = {
    'dept_management': 'الإدارة', 'dept_sales': 'المبيعات', 'dept_procurement': 'المشتريات',
    'dept_warehouse': 'المخازن', 'dept_plant': 'الإنتاج / المصنع', 'dept_finance': 'المالية',
    'dept_hr': 'الموارد البشرية', 'dept_logistics': 'النقل واللوجستيات',
    'job_gm': 'المدير العام', 'job_sales_mgr': 'مدير المبيعات', 'job_sales_rep': 'مندوب مبيعات',
    'job_showroom': 'أمين صندوق المعرض', 'job_purchasing': 'مسؤول مشتريات',
    'job_wh_mgr': 'مدير المخازن', 'job_storekeeper': 'أمين مخزن', 'job_plant_mgr': 'مدير المصنع',
    'job_operator': 'مشغل إنتاج', 'job_qc': 'مهندس مراقبة الجودة', 'job_fin_mgr': 'مدير مالي',
    'job_accountant': 'محاسب', 'job_hr_spec': 'أخصائي موارد بشرية ومرتبات',
    'job_logistics': 'منسق نقل', 'job_driver': 'سائق شاحنة',
    'cat_building': 'مواد البناء', 'cat_cement': 'الأسمنت', 'cat_steel': 'حديد التسليح',
    'cat_bricks': 'الطوب والبلوك', 'cat_aggregates': 'الرمل والزلط',
    'cat_tiles': 'السيراميك والبورسلين', 'cat_paints': 'الدهانات', 'cat_plumbing': 'السباكة والكهرباء',
    'cat_wood': 'الأخشاب والجبس',
    'leave_annual': 'الإجازة السنوية (21 / 30 يوم)', 'leave_casual': 'الإجازة العارضة (6 أيام)',
    'leave_sick': 'الإجازة المرضية', 'leave_hajj': 'إجازة الحج', 'leave_unpaid': 'إجازة بدون مرتب',
    'journal_cib': 'البنك التجاري الدولي - جنيه', 'journal_nbe': 'البنك الأهلي المصري - جنيه',
    'journal_cash': 'النقدية - الخزينة الرئيسية',
    'pterm_60': '60 يوم', 'pterm_30': '30 يوم', 'pterm_50_50': '50% مقدم و50% عند التسليم',
    'fp_b2b': 'شركات - مسجلة ضريبياً', 'fp_b2c': 'أفراد - تجزئة', 'fp_exempt': 'مبيعات معفاة',
    'wh_alex': 'مخزن فرع الإسكندرية', 'plan_sites': 'المشروعات / المواقع', 'plan_departments': 'الإدارات',
    'prod_cem_opc425': 'أسمنت بورتلاندي 42.5 (سائب)', 'prod_cem_opc425_bag': 'أسمنت بورتلاندي 42.5 - شكارة 50 كجم',
    'prod_reb_12': 'حديد تسليح 12 مم', 'prod_reb_16': 'حديد تسليح 16 مم',
    'prod_sand_coarse': 'رمل خشن', 'prod_gravel_1': 'زلط (دولوميت 10-20 مم)',
    'prod_block_20': 'طوب أسمنتي مفرغ 20×20×40', 'prod_brick_red': 'طوب أحمر',
    'prod_tile_cer_40': 'بلاط سيراميك أرضيات 40×40', 'prod_tile_por_60': 'بورسلين 60×60 لامع',
    'prod_mortar_rm': 'مونة جاهزة - شكارة 25 كجم', 'prod_adhesive': 'لاصق بلاط - شكارة 25 كجم',
    'prod_svc_delivery': 'توصيل للموقع (سيارة نقل)',
}


class EgBmSeed(models.AbstractModel):
    _inherit = 'eg.bm.seed'

    @api.model
    def _seed_translations(self, company):
        """Arabic names for the key records (the language stays optional)."""
        lang = self.env['res.lang'].with_context(active_test=False).search([('code', '=', AR)], limit=1)
        if not lang:
            return
        if not lang.active:
            self.env['res.lang']._activate_lang(AR)
        for name, arabic in TRANSLATIONS.items():
            rec = self._ref(name)
            if not rec:
                continue
            rec.update_field_translations('name', {AR: arabic})
