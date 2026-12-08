from django.contrib import admin, messages
from django.contrib.admin import AdminSite
from django.contrib.auth import get_user_model
from django.contrib.auth.models import User, Group
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin, GroupAdmin
from django.db.models.deletion import ProtectedError
from django.utils.translation import gettext_lazy as _
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils.html import format_html, format_html_join
from django import forms
from django.db import models
from django.forms import CheckboxSelectMultiple
from ckeditor.widgets import CKEditorWidget
from ckeditor_uploader.widgets import CKEditorUploadingWidget
from .models import (
    SurveyCategory, Survey, Question, Choice, SurveyResponse, Answer,
    LuckyDrawEntry, UserProfile, Country, EmailVerification, MilestoneAchievement,
    Poll, PollQuestion, PollChoice, PollResponse, PollAnswer, CountryLuckyDrawConfig,
    WalletTransaction, UserWallet, WalletWithdrawalRequest, JournalPost, JournalCategory, PrivacyPolicy, AboutUs, Advertiser, DirectMarketing,
    MonthlyDrawEligibleUser, UserSurveyProgress, MonthlyDrawNumbers, MonthlyDrawSettlement, SurveySuspension,
    Charity,
)
from django.utils.safestring import mark_safe
from django.urls import path
from django.http import JsonResponse, HttpResponseRedirect
from django.db.models import (
    Count, Max, Q, Sum, F, OuterRef, Subquery, IntegerField, ExpressionWrapper,
    Case, When, Value, DateTimeField, BooleanField,
)
from .lucky_draw import LuckyDrawView, month_bounds
from django.db.models.functions import Coalesce
from django.conf import settings
from django.utils import timezone
from datetime import timedelta

# Custom Admin Site
class SurveyAdminSite(AdminSite):
    site_header = _('Sudraw Administration')
    site_title = _('Sudraw Admin')
    index_title = _('Welcome to Sudraw Admin')
    
    def index(self, request, extra_context=None):
        """Admin home page: key figures, recent completions and the models grouped into sections."""
        from .admin_dashboard import dashboard_stats, grouped_models
        context = {
            **dashboard_stats(self.name),
            'sections': grouped_models(self.get_app_list(request)),
            **(extra_context or {}),
        }
        return super().index(request, context)

    def get_app_list(self, request, app_label=None):
        """
        Return a sorted list of all the installed apps that have been
        registered in this site.
        """
        app_dict = self._build_app_dict(request)
        
        # Sort the apps alphabetically.
        app_list = sorted(app_dict.values(), key=lambda x: x['name'].lower())
        
        # Sort the models alphabetically within each app.
        for app in app_list:
            app['models'].sort(key=lambda x: x['name'])
            
        return app_list


class SafeDeleteAdminMixin:
    """Adds a per-row delete link in list display and handles delete failures gracefully."""

    def get_list_display(self, request):
        list_display = super().get_list_display(request)
        if self.has_delete_permission(request) and 'delete_link' not in list_display:
            return list_display + ('delete_link',)
        return list_display

    def delete_link(self, obj):
        # Provide a direct link to the admin delete confirmation page for the object
        opts = obj._meta
        url = reverse(f'admin:{opts.app_label}_{opts.model_name}_delete', args=[obj.pk])
        return format_html('<a class="deletelink" href="{}">Delete</a>', url)
    delete_link.short_description = 'Delete'

    def _format_protected_error(self, obj_label, exc: ProtectedError) -> str:
        protected = getattr(exc, 'protected_objects', None)
        if protected:
            names = sorted({str(o) for o in protected})
            if len(names) > 5:
                sample = ", ".join(names[:5])
                sample += f" +{len(names) - 5} more"
            else:
                sample = ", ".join(names)
            return f"Cannot delete {obj_label}: it is referenced by {sample}. Delete those first."
        return f"Cannot delete {obj_label}: {exc}"

    def delete_model(self, request, obj):
        try:
            super().delete_model(request, obj)
        except ProtectedError as e:
            messages.error(request, self._format_protected_error(obj, e))

    def delete_queryset(self, request, queryset):
        try:
            super().delete_queryset(request, queryset)
        except ProtectedError as e:
            messages.error(request, self._format_protected_error('selected items', e))


class ChoiceInline(admin.TabularInline):
    model = Choice
    extra = 1
    fields = ('choice_text', 'is_disqualifying')
    show_change_link = True


class PollChoiceInline(admin.TabularInline):
    model = PollChoice
    extra = 1
    fields = ('choice_text', 'order')


class PollQuestionInline(admin.TabularInline):
    model = PollQuestion
    extra = 1
    fields = ('question_text', 'question_type', 'is_required', 'order')
    show_change_link = True


class PollAnswerInline(admin.TabularInline):
    model = PollAnswer
    extra = 0
    readonly_fields = ('question', 'get_answer_display')
    fields = ('question', 'get_answer_display')
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False

    def get_answer_display(self, obj):
        if obj.question.question_type == 'text':
            return obj.text_answer
        if obj.question.question_type == 'rating':
            return obj.rating_value
        return ", ".join(choice.choice_text for choice in obj.selected_choices.all())
    get_answer_display.short_description = 'Answer'


class PollAdmin(SafeDeleteAdminMixin, admin.ModelAdmin):
    inlines = [PollQuestionInline]
    list_display = ('title', 'country', 'question_count', 'response_count', 'is_active', 'order', 'created_at')
    list_filter = ('country', 'is_active', 'created_at')
    search_fields = ('title', 'description', 'country__name')
    list_select_related = ('country',)
    fields = ('title', 'description', 'country', 'is_active', 'order')

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('country').prefetch_related('questions', 'responses')

    def question_count(self, obj):
        return obj.questions.count()
    question_count.short_description = 'Questions'

    def response_count(self, obj):
        return obj.responses.count()
    response_count.short_description = 'Responses'


class PollQuestionAdmin(SafeDeleteAdminMixin, admin.ModelAdmin):
    inlines = [PollChoiceInline]
    list_display = ('question_text', 'poll', 'question_type', 'is_required', 'order', 'created_at')
    list_filter = ('question_type', 'is_required', 'poll__country', 'poll')
    search_fields = ('question_text', 'poll__title')
    list_select_related = ('poll', 'poll__country')


class PollResponseAdmin(SafeDeleteAdminMixin, admin.ModelAdmin):
    inlines = [PollAnswerInline]
    list_display = ('id', 'user', 'poll', 'country', 'submitted_at')
    list_filter = ('poll', 'poll__country', 'submitted_at')
    readonly_fields = ('user', 'poll', 'submitted_at')
    search_fields = ('user__username', 'user__email', 'poll__title')
    list_select_related = ('user', 'poll', 'poll__country')

    def country(self, obj):
        return obj.poll.country
    country.short_description = 'Country'


class CountryLuckyDrawConfigAdmin(SafeDeleteAdminMixin, admin.ModelAdmin):
    list_display = ('country', 'category_sample_cap', 'category_completion_reward', 'prize_display', 'poll_count_required', 'time_zone', 'currency_code', 'is_active', 'updated_at')
    list_filter = ('is_active', 'currency_code', 'country')
    search_fields = ('country__name', 'country__code', 'currency_code')
    list_select_related = ('country',)
    list_editable = ('category_sample_cap', 'category_completion_reward')

    def prize_display(self, obj):
        return obj.get_prize_display()
    prize_display.short_description = 'Quick draw prize'

    def monthly_prize_display(self, obj):
        return obj.get_monthly_prize_display() or '-'
    monthly_prize_display.short_description = 'Monthly draw prize'


class WalletTransactionAdmin(admin.ModelAdmin):
    list_display = ('profile', 'transaction_type', 'amount_display', 'description', 'balance_after_display', 'created_at')
    list_filter = ('transaction_type', 'currency_code', 'created_at')
    search_fields = ('profile__user__username', 'profile__user__email', 'description')
    readonly_fields = (
        'profile', 'transaction_type', 'amount', 'currency_code',
        'currency_symbol', 'description', 'lucky_draw_entry',
        'balance_after', 'created_at'
    )
    list_select_related = ('profile', 'profile__user', 'lucky_draw_entry')
    date_hierarchy = 'created_at'

    def amount_display(self, obj):
        return obj.amount_display
    amount_display.short_description = 'Amount'

    def balance_after_display(self, obj):
        return obj.balance_after_display
    balance_after_display.short_description = 'Balance After'

    def has_add_permission(self, request):
        return False


class CharityAdmin(admin.ModelAdmin):
    """Charities users can donate their withdrawals to (+20% from Sudraw)."""
    list_display = ('name', 'registration_number', 'website', 'is_active', 'order', 'donations_approved')
    list_editable = ('is_active', 'order')
    search_fields = ('name', 'registration_number')

    @admin.display(description='Approved donations')
    def donations_approved(self, obj):
        return obj.donations.filter(status=WalletWithdrawalRequest.STATUS_APPROVED).count()


class WalletWithdrawalRequestAdmin(admin.ModelAdmin):
    list_display = (
        'profile', 'amount_display', 'payment_method', 'charity', 'charity_total_display', 'country',
        'status', 'created_at', 'reviewed_by', 'reviewed_at'
    )
    list_filter = ('status', 'payment_method', 'charity', 'country', 'currency_code', 'created_at')
    search_fields = (
        'profile__user__username', 'profile__user__email', 'full_name',
        'email', 'paypal_email', 'bank_name', 'bank_account_number',
        'routing_number', 'sort_code', 'iban', 'nuban_number',
        'gift_card_brand', 'gift_card_email'
    )
    readonly_fields = (
        'profile', 'full_name', 'email', 'amount', 'currency_code',
        'currency_symbol', 'country', 'payment_method', 'paypal_email',
        'bank_account_name', 'bank_name', 'bank_account_number',
        'routing_number', 'sort_code', 'iban', 'nuban_number',
        'transit_number', 'institution_number', 'gift_card_brand',
        'gift_card_email', 'charity', 'charity_bonus_percent', 'charity_bonus_amount',
        'charity_total_amount', 'notes', 'reviewed_by', 'reviewed_at',
        'wallet_transaction', 'created_at', 'updated_at'
    )
    fieldsets = (
        ('Request', {
            'fields': (
                'profile', 'full_name', 'email', 'amount', 'currency_code',
                'currency_symbol', 'country', 'payment_method', 'status',
                'admin_note'
            )
        }),
        ('PayPal Details', {'fields': ('paypal_email',)}),
        ('Bank Details', {
            'fields': (
                'bank_account_name', 'bank_name', 'bank_account_number',
                'routing_number', 'sort_code', 'iban', 'nuban_number',
                'transit_number', 'institution_number'
            )
        }),
        ('Gift Card Details', {'fields': ('gift_card_brand', 'gift_card_email')}),
        ('Charity Donation', {
            'description': 'The wallet is debited the amount; Sudraw pays the charity the amount plus the bonus.',
            'fields': ('charity', 'charity_bonus_percent', 'charity_bonus_amount', 'charity_total_amount'),
        }),
        ('Review', {'fields': ('reviewed_by', 'reviewed_at', 'wallet_transaction', 'notes')}),
        ('Timestamps', {'fields': ('created_at', 'updated_at')}),
    )
    actions = ('approve_requests', 'reject_requests')
    list_select_related = ('profile', 'profile__user', 'country', 'reviewed_by', 'wallet_transaction')

    METHOD_SECTIONS = {
        WalletWithdrawalRequest.PAYMENT_METHOD_PAYPAL: 'PayPal Details',
        WalletWithdrawalRequest.PAYMENT_METHOD_BANK: 'Bank Details',
        WalletWithdrawalRequest.PAYMENT_METHOD_GIFT_CARD: 'Gift Card Details',
        WalletWithdrawalRequest.PAYMENT_METHOD_CHARITY: 'Charity Donation',
    }

    def get_fieldsets(self, request, obj=None):
        """Only the payment details for the method this request uses."""
        fieldsets = super().get_fieldsets(request, obj)
        if obj is None:
            return fieldsets
        method_sections = set(self.METHOD_SECTIONS.values())
        keep = self.METHOD_SECTIONS.get(obj.payment_method)
        return [fs for fs in fieldsets if fs[0] not in method_sections or fs[0] == keep]
    date_hierarchy = 'created_at'

    def amount_display(self, obj):
        return obj.amount_display
    amount_display.short_description = 'Amount'

    def save_model(self, request, obj, form, change):
        requested_status = obj.status
        old_status = None
        if change:
            old_status = WalletWithdrawalRequest.objects.only('status').get(pk=obj.pk).status

        if change and old_status != WalletWithdrawalRequest.STATUS_PENDING and requested_status != old_status:
            obj.status = old_status
            messages.error(request, 'Reviewed withdrawal requests cannot have their status changed.')
            super().save_model(request, obj, form, change)
            return

        if change and old_status == WalletWithdrawalRequest.STATUS_PENDING and requested_status in (
            WalletWithdrawalRequest.STATUS_APPROVED,
            WalletWithdrawalRequest.STATUS_REJECTED,
        ):
            obj.status = old_status
            super().save_model(request, obj, form, change)
            obj.refresh_from_db()
            try:
                if requested_status == WalletWithdrawalRequest.STATUS_APPROVED:
                    obj.approve(reviewed_by=request.user)
                    messages.success(request, 'Withdrawal approved and wallet balance debited.')
                else:
                    obj.reject(reviewed_by=request.user)
                    messages.success(request, 'Withdrawal request rejected.')
            except Exception as exc:
                messages.error(request, str(exc))
            return

        super().save_model(request, obj, form, change)

    def approve_requests(self, request, queryset):
        approved = 0
        for withdrawal in queryset.filter(status=WalletWithdrawalRequest.STATUS_PENDING):
            try:
                withdrawal.approve(reviewed_by=request.user)
                approved += 1
            except Exception as exc:
                messages.error(request, f'{withdrawal}: {exc}')
        if approved:
            messages.success(request, f'{approved} withdrawal request(s) approved.')
    approve_requests.short_description = 'Approve selected pending withdrawal requests'

    def reject_requests(self, request, queryset):
        rejected = 0
        for withdrawal in queryset.filter(status=WalletWithdrawalRequest.STATUS_PENDING):
            try:
                withdrawal.reject(reviewed_by=request.user)
                rejected += 1
            except Exception as exc:
                messages.error(request, f'{withdrawal}: {exc}')
        if rejected:
            messages.success(request, f'{rejected} withdrawal request(s) rejected.')
    reject_requests.short_description = 'Reject selected pending withdrawal requests'

    def has_add_permission(self, request):
        return False


class WalletTransactionInline(admin.TabularInline):
    model = WalletTransaction
    fk_name = 'profile'
    extra = 0
    can_delete = False
    show_change_link = True
    fields = (
        'created_at', 'transaction_type', 'amount_display',
        'description', 'balance_after_display', 'lucky_draw_entry'
    )
    readonly_fields = fields
    ordering = ('-created_at',)

    def amount_display(self, obj):
        return obj.amount_display
    amount_display.short_description = 'Amount'

    def balance_after_display(self, obj):
        return obj.balance_after_display
    balance_after_display.short_description = 'Balance After'

    def has_add_permission(self, request, obj=None):
        return False


class UserWalletAdmin(admin.ModelAdmin):
    inlines = [WalletTransactionInline]
    list_display = (
        'user', 'email', 'country', 'wallet_balance_display',
        'transaction_count', 'last_transaction_at'
    )
    list_filter = ('country',)
    search_fields = ('user__username', 'user__email', 'user__first_name', 'user__last_name')
    readonly_fields = (
        'user', 'email', 'country', 'phone_number', 'wallet_balance_display',
        'created_at', 'updated_at'
    )
    fields = (
        'user', 'email', 'country', 'phone_number', 'wallet_balance_display',
        'created_at', 'updated_at'
    )
    list_select_related = ('user', 'country')
    ordering = ('user__username',)

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(
            transaction_total=Count('wallet_transactions'),
            last_transaction=Max('wallet_transactions__created_at'),
        )

    def email(self, obj):
        return obj.user.email
    email.short_description = 'Email'
    email.admin_order_field = 'user__email'

    def wallet_balance_display(self, obj):
        return obj.wallet_display
    wallet_balance_display.short_description = 'Wallet Balance'
    wallet_balance_display.admin_order_field = 'wallet_balance'

    def transaction_count(self, obj):
        return obj.transaction_total
    transaction_count.short_description = 'Transactions'
    transaction_count.admin_order_field = 'transaction_total'

    def last_transaction_at(self, obj):
        return obj.last_transaction
    last_transaction_at.short_description = 'Last Transaction'
    last_transaction_at.admin_order_field = 'last_transaction'

    def has_add_permission(self, request):
        return False


def selected_draw_month(request):
    """(year, month) from the admin's ?month=YYYY-MM, or None for "this month"."""
    try:
        year, month = (int(part) for part in request.GET.get('month', '').split('-'))
        if 1 <= month <= 12:
            return year, month
    except ValueError:
        pass
    return None


def country_draw_month(config, year_month):
    """(month_start, next_month_start, is_current_month) for one country, on its own clock."""
    now, month_start, next_month_start = month_bounds(config.tzinfo)
    if year_month:
        year, month = year_month
        month_start = month_start.replace(year=year, month=month)
        if month == 12:
            next_month_start = month_start.replace(year=year + 1, month=1)
        else:
            next_month_start = month_start.replace(month=month + 1)
    return month_start, next_month_start, month_start <= now < next_month_start


class MonthlyDrawMonthFilter(admin.SimpleListFilter):
    """Picks the month the other Monthly-draw columns and filters refer to, and
    limits the list to that month's qualified users: people who newly reached a
    milestone in it. Same rule as the draw's minimum-qualifiers count and the
    profile's "Qualified Users This Month"."""
    title = 'month'
    parameter_name = 'month'

    def lookups(self, request, model_admin):
        month = timezone.localtime().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        choices = []
        for _ in range(12):
            choices.append((month.strftime('%Y-%m'), month.strftime('%B %Y')))
            month = (month - timedelta(days=1)).replace(day=1)
        return choices

    def queryset(self, request, queryset):
        if self.value():
            return queryset.filter(milestones_by_month_end__gt=F('milestones_before_month'))
        return queryset


class MonthlyAttemptsFilter(admin.SimpleListFilter):
    title = 'attempts available'
    parameter_name = 'attempts'

    def lookups(self, request, model_admin):
        return (('yes', 'Has attempts'), ('no', 'No attempts left'))

    def queryset(self, request, queryset):
        if self.value() == 'yes':
            return queryset.filter(attempts_available__gt=0)
        if self.value() == 'no':
            return queryset.filter(attempts_available__lte=0)
        return queryset


class MonthlyWinnerFilter(admin.SimpleListFilter):
    title = 'monthly winner'
    parameter_name = 'winner'

    def lookups(self, request, model_admin):
        return (
            ('this_month', 'Won in selected month'),
            ('ever', 'Won ever'),
            ('never', 'Never won'),
        )

    def queryset(self, request, queryset):
        if self.value() == 'this_month':
            return queryset.filter(monthly_wins_in_month__gt=0)
        if self.value() == 'ever':
            return queryset.filter(monthly_wins__gt=0)
        if self.value() == 'never':
            return queryset.filter(monthly_wins=0)
        return queryset


class NewMilestoneThisMonthFilter(admin.SimpleListFilter):
    """Users who count toward the selected month's MONTHLY_MIN_QUALIFIERS quorum."""
    title = 'new milestone in selected month'
    parameter_name = 'new_milestone'

    def lookups(self, request, model_admin):
        return (('yes', 'Yes (counts toward quorum)'), ('no', 'No'))

    def queryset(self, request, queryset):
        if self.value() == 'yes':
            return queryset.filter(milestones_by_month_end__gt=F('milestones_before_month'))
        if self.value() == 'no':
            return queryset.filter(milestones_by_month_end__lte=F('milestones_before_month'))
        return queryset


class MonthlyDrawEligibleUserAdmin(admin.ModelAdmin):
    """Read-only list of users in Monthly-draw countries who have reached the
    MONTHLY_SURVEYS_REQUIRED milestone at least once."""
    list_display = (
        'user', 'full_name', 'email', 'country', 'total_surveys_display',
        'attempts_display', 'new_milestone_this_month', 'played_in_month', 'monthly_wins_display',
        'won_this_month', 'last_monthly_play_display',
    )
    list_filter = (
        MonthlyDrawMonthFilter, 'country', MonthlyWinnerFilter, MonthlyAttemptsFilter,
        NewMilestoneThisMonthFilter,
    )
    search_fields = ('user__username', 'user__email', 'user__first_name', 'user__last_name')
    list_select_related = ('user', 'country')
    list_per_page = 50

    def get_queryset(self, request):
        required = max(1, settings.LUCKY_DRAW_CONFIG.get('MONTHLY_SURVEYS_REQUIRED', 100))
        year_month = selected_draw_month(request)
        configs = list(CountryLuckyDrawConfig.objects.filter(is_active=True, monthly_prize_amount__isnull=False))

        # Each row's month runs on its own country's clock (see CountryLuckyDrawConfig.time_zone).
        starts, nexts, currents = [], [], []
        for config in configs:
            month_start, next_month_start, is_current = country_draw_month(config, year_month)
            starts.append(When(country_id=config.country_id, then=Value(month_start)))
            nexts.append(When(country_id=config.country_id, then=Value(next_month_start)))
            currents.append(When(country_id=config.country_id, then=Value(is_current)))
        row_month_start = Case(*starts, default=Value(None), output_field=DateTimeField())
        row_next_month_start = Case(*nexts, default=Value(None), output_field=DateTimeField())
        row_is_current_month = Case(*currents, default=Value(False), output_field=BooleanField())

        # Attempts follow each country's current (or next) draw cycle, as on the draw page.
        cycle_starts, cycle_ends = [], []
        draw_view = LuckyDrawView()
        for config in configs:
            _draw_day, (cycle_start, cycle_end) = draw_view.get_monthly_cycle(config)
            cycle_starts.append(When(country_id=config.country_id, then=Value(cycle_start)))
            cycle_ends.append(When(country_id=config.country_id, then=Value(cycle_end)))
        row_cycle_start = Case(*cycle_starts, default=Value(None), output_field=DateTimeField())
        row_cycle_end = Case(*cycle_ends, default=Value(None), output_field=DateTimeField())

        monthly = LuckyDrawEntry.objects.filter(user=OuterRef('user'), draw_type=LuckyDrawEntry.DRAW_TYPE_MONTHLY)
        monthly_in_month = monthly.filter(
            created_at__gte=OuterRef('row_month_start'), created_at__lt=OuterRef('row_next_month_start'),
        )
        monthly_wins = monthly.filter(is_winner=True)

        def count_of(qs):
            return Coalesce(
                Subquery(qs.values('user').annotate(c=Count('id')).values('c'), output_field=IntegerField()),
                0,
            )

        total_surveys = Coalesce(
            Subquery(
                UserSurveyProgress.objects.filter(user=OuterRef('user'))
                .values('user').annotate(t=Sum('completed_count')).values('t'),
                output_field=IntegerField(),
            ),
            0,
        )
        surveys_before_month = count_of(
            SurveyResponse.objects.filter(
                user=OuterRef('user'), completed_at__isnull=False, completed_at__lt=OuterRef('row_month_start'),
            )
        )
        # For the current month the quorum counts against the live total (as the
        # draw does); for a past month, against completions up to that month's end.
        surveys_by_month_end = Case(
            When(row_is_current_month=True, then=F('total_surveys')),
            default=count_of(
                SurveyResponse.objects.filter(
                    user=OuterRef('user'), completed_at__isnull=False,
                    completed_at__lt=OuterRef('row_next_month_start'),
                )
            ),
            output_field=IntegerField(),
        )
        surveys_before_cycle = count_of(
            SurveyResponse.objects.filter(
                user=OuterRef('user'), completed_at__isnull=False, completed_at__lt=OuterRef('row_cycle_start'),
            )
        )
        attempts_used_in_cycle = count_of(
            monthly.filter(created_at__gte=OuterRef('row_cycle_start'), created_at__lt=OuterRef('row_cycle_end'))
        )

        return (
            super().get_queryset(request)
            .filter(
                country__lucky_draw_config__is_active=True,
                country__lucky_draw_config__monthly_prize_amount__isnull=False,
            )
            .annotate(
                row_month_start=row_month_start,
                row_next_month_start=row_next_month_start,
                row_is_current_month=row_is_current_month,
                row_cycle_start=row_cycle_start,
                row_cycle_end=row_cycle_end,
            )
            .annotate(
                total_surveys=total_surveys,
                surveys_before_month=surveys_before_month,
                surveys_before_cycle=surveys_before_cycle,
                attempts_used_in_cycle=attempts_used_in_cycle,
                monthly_wins=count_of(monthly_wins),
                monthly_wins_in_month=count_of(monthly_in_month.filter(is_winner=True)),
                monthly_plays_in_month=count_of(monthly_in_month),
                last_monthly_play=Subquery(monthly.order_by('-created_at').values('created_at')[:1]),
            )
            .annotate(
                attempts_available=ExpressionWrapper(
                    F('total_surveys') / required - F('surveys_before_cycle') / required - F('attempts_used_in_cycle'),
                    output_field=IntegerField(),
                ),
                milestones_by_month_end=ExpressionWrapper(surveys_by_month_end / required, output_field=IntegerField()),
                milestones_before_month=ExpressionWrapper(
                    F('surveys_before_month') / required, output_field=IntegerField(),
                ),
            )
            .filter(total_surveys__gte=required)
            .order_by('-total_surveys')
        )

    def full_name(self, obj):
        return obj.user.get_full_name()
    full_name.short_description = 'Name'
    full_name.admin_order_field = 'user__last_name'

    def email(self, obj):
        return obj.user.email
    email.short_description = 'Email'
    email.admin_order_field = 'user__email'

    def total_surveys_display(self, obj):
        return obj.total_surveys
    total_surveys_display.short_description = 'Surveys completed'
    total_surveys_display.admin_order_field = 'total_surveys'

    def attempts_display(self, obj):
        return max(0, obj.attempts_available)
    attempts_display.short_description = 'Attempts available'
    attempts_display.admin_order_field = 'attempts_available'

    @admin.display(boolean=True, description='New milestone in month')
    def new_milestone_this_month(self, obj):
        return obj.milestones_by_month_end > obj.milestones_before_month

    @admin.display(description='Monthly plays in month', ordering='monthly_plays_in_month')
    def played_in_month(self, obj):
        return obj.monthly_plays_in_month

    def monthly_wins_display(self, obj):
        return obj.monthly_wins
    monthly_wins_display.short_description = 'Monthly wins'
    monthly_wins_display.admin_order_field = 'monthly_wins'

    @admin.display(boolean=True, description='Won in month', ordering='monthly_wins_in_month')
    def won_this_month(self, obj):
        return obj.monthly_wins_in_month > 0

    def last_monthly_play_display(self, obj):
        return obj.last_monthly_play
    last_monthly_play_display.short_description = 'Last Monthly play'
    last_monthly_play_display.admin_order_field = 'last_monthly_play'

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class MonthlyDrawNumbersAdmin(admin.ModelAdmin):
    list_display = ('country', 'year', 'month', 'winning_numbers_display', 'created_at')
    list_filter = ('country', 'year', 'month')
    readonly_fields = ('country', 'year', 'month', 'winning_numbers', 'created_at')

    def winning_numbers_display(self, obj):
        return ', '.join(str(n) for n in obj.winning_numbers)
    winning_numbers_display.short_description = 'Winning numbers'

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


class MonthlyDrawSettlementAdmin(admin.ModelAdmin):
    list_display = ('country', 'draw_date', 'qualifiers', 'quorum_met', 'paid_users', 'settled_at')
    list_filter = ('country', 'quorum_met')
    readonly_fields = ('country', 'draw_date', 'qualifiers', 'quorum_met', 'paid_users', 'settled_at')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


class MilestoneAchievementAdmin(admin.ModelAdmin):
    list_display = (
        'user', 'milestone_type', 'threshold', 'achieved_value',
        'prize_name', 'achieved_at', 'email_sent_at'
    )
    list_filter = ('milestone_type', 'email_sent_at', 'achieved_at')
    search_fields = ('user__username', 'user__email', 'prize_name')
    readonly_fields = ('achieved_at', 'email_sent_at')

class QuestionAdminForm(forms.ModelForm):
    category = forms.ModelChoiceField(
        queryset=SurveyCategory.objects.all(),
        required=False,
        label='Category',
        help_text='Select a category to filter surveys'
    )
    country = forms.ModelChoiceField(
        queryset=Country.objects.all(),
        required=False,
        label='Country',
        help_text='Select a country to filter surveys'
    )

    class Meta:
        model = Question
        fields = '__all__'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Survey picker: "Cinema — United Kingdom", grouped by country (type a country
        # name in the picker's filter box to narrow the list).
        if 'surveys' in self.fields:
            self.fields['surveys'].queryset = Survey.objects.select_related('category__country').order_by(
                'category__country__name', 'name')
            self.fields['surveys'].help_text = (
                'Each survey is listed with its country, e.g. "Cinema — United Kingdom". '
                'Type a country or survey name in the filter box to find it.')
        # If editing an existing question, get the first survey's category and country
        if self.instance and self.instance.pk and self.instance.surveys.exists():
            survey = self.instance.surveys.first()
            self.fields['category'].initial = survey.category
            if survey.category and hasattr(survey.category, 'country'):
                self.fields['country'].initial = survey.category.country

    def clean(self):
        cleaned_data = super().clean()
        # Remove category and region from cleaned_data as they're not model fields
        cleaned_data.pop('category', None)
        cleaned_data.pop('country', None)
        return cleaned_data
        
@admin.register(Question)
class QuestionAdmin(SafeDeleteAdminMixin, admin.ModelAdmin):
    form = QuestionAdminForm
    list_display = ('question_text', 'topic', 'section_title', 'question_type', 'is_required', 'order',
                    'country_column', 'survey_links', 'created_at')
    list_filter = ('question_type', 'is_required', 'surveys__category__country', 'surveys__category')
    search_fields = ('question_text', 'topic', 'surveys__name', 'surveys__category__country__name')
    list_editable = ('order', 'is_required')
    list_per_page = 20
    save_on_top = True
    filter_horizontal = ('surveys',)
    inlines = [ChoiceInline]  # Add this line to include the ChoiceInline
    readonly_fields = ('belongs_to',)

    fieldsets = (
        ('Survey and country', {
            'fields': ('belongs_to',),
        }),
        (None, {
            'fields': ('topic', 'question_text', 'section_title', 'question_type', 'is_required', 'order', 'surveys')
        }),
    )

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related('surveys__category__country')

    def _survey_countries(self, obj):
        return sorted({s.category.country for s in obj.surveys.all() if s.category and s.category.country},
                      key=lambda c: c.name)

    @admin.display(description='Country')
    def country_column(self, obj):
        countries = self._survey_countries(obj)
        if not countries:
            return format_html('<span class="sd-badge sd-badge-muted">No survey</span>')
        return format_html_join(' ', '<span class="sd-badge sd-badge-info">{}</span>', ((c.name,) for c in countries))

    @admin.display(description='Belongs to')
    def belongs_to(self, obj):
        """Which survey(s) and country this question is in, shown at the top of the page."""
        surveys = list(obj.surveys.all()) if obj and obj.pk else []
        if not surveys:
            return format_html('<span class="sd-badge sd-badge-muted">Not in any survey yet</span>'
                               '<span class="sd-sub">Choose the survey below; each one is listed with its country.</span>')
        return format_html_join(
            format_html('<br>'),
            '<span class="sd-badge sd-badge-info">{}</span> <a href="{}"><strong>{}</strong></a>{}',
            ((s.category.country.name if s.category and s.category.country else 'No country',
              reverse(f'{self.admin_site.name}:surveys_survey_change', args=[s.id]),
              s.name,
              f' · {s.category.name}' if s.category and s.category.name != s.name else '')
             for s in surveys),
        )

    @admin.display(description='Surveys')
    def survey_links(self, obj):
        surveys = list(obj.surveys.all())
        if not surveys:
            return '-'
        return format_html_join(
            ', ', '<a href="{}">{}</a>',
            ((reverse(f'{self.admin_site.name}:surveys_survey_change', args=[s.id]), str(s)) for s in surveys))
    
    def get_form(self, request, obj=None, **kwargs):
        form = super().get_form(request, obj, **kwargs)
        # Add the country and category fields to the form
        form.base_fields['country'] = forms.ModelChoiceField(
            queryset=Country.objects.all(),
            required=False,
            label='Country',
            help_text='Filter surveys by country'
        )
        form.base_fields['category'] = forms.ModelChoiceField(
            queryset=SurveyCategory.objects.all(),
            required=False,
            label='Category',
            help_text='Filter surveys by category'
        )
        return form
    
    class Media:
        js = (
            'admin/js/vendor/jquery/jquery.min.js',  # Ensure jQuery is loaded first
            'surveys/js/question-admin.js',
        )
    def get_urls(self):
        urls = super().get_urls()
        custom_urls = [
            path(
                'get-surveys/',
                self.admin_site.admin_view(self.get_surveys),
                name='get_surveys',
            ),
        ]
        return custom_urls + urls
    def get_surveys(self, request):
        category_id = request.GET.get('category_id')
        country_id = request.GET.get('country_id')
        
        surveys = Survey.objects.all()
        if category_id:
            surveys = surveys.filter(category_id=category_id)
        if country_id:
            surveys = surveys.filter(category__country_id=country_id)
            
        return JsonResponse([
            {'id': s.id, 'name': str(s)}
            for s in surveys
        ], safe=False)
    def save_model(self, request, obj, form, change):
        # First save the question without M2M
        super().save_model(request, obj, form, change)
        
        # Then handle the M2M relationship
        if 'surveys' in form.cleaned_data:
            obj.surveys.set(form.cleaned_data['surveys'])

class QuestionInline(admin.TabularInline):
    model = Question.surveys.through
    extra = 1
    verbose_name = "Question"
    verbose_name_plural = "Questions"
    fields = ('question_display',)  # Show only the display field
    readonly_fields = ('question_display',)
    can_delete = True  # This enables the delete checkbox
    show_change_link = True
    
    def question_display(self, obj):
        if obj and hasattr(obj, 'question'):
            return obj.question.question_text
        return "No question selected"
    question_display.short_description = 'Question'
    
    def get_formset(self, request, obj=None, **kwargs):
        formset = super().get_formset(request, obj, **kwargs)
        if obj and obj.category and 'question' in formset.form.base_fields:
            formset.form.base_fields['question'].queryset = Question.objects.filter(
                surveys__category=obj.category
            ).distinct()
        return formset
    
    def get_fields(self, request, obj=None):
        # Only show the display field
        return ('question_display',)
    
    def has_add_permission(self, request, obj=None):
        # Only allow adding questions when editing an existing survey
        return obj is not None and obj.pk is not None


class CountryAdmin(SafeDeleteAdminMixin, admin.ModelAdmin):
    list_display = ('name', 'code', 'is_active', 'created_at')
    list_filter = ('is_active', 'created_at')
    search_fields = ('name', 'code')
    list_editable = ('is_active',)
    list_per_page = 20
    ordering = ('name',)
    
    actions = ['populate_countries']
    
    def populate_countries(self, request, queryset):
        from django_countries import countries
        from django.db import transaction
        
        created_count = 0
        updated_count = 0
        
        with transaction.atomic():
            for code, name in countries:
                country, created = Country.objects.get_or_create(
                    code=code,
                    defaults={'name': name}
                )
                if not created and country.name != name:
                    country.name = name
                    country.save()
                    updated_count += 1
                elif created:
                    created_count += 1
        
        self.message_user(
            request,
            f'Successfully populated countries. Created: {created_count}, Updated: {updated_count}.'
        )
    populate_countries.short_description = 'Populate countries from django-countries'


class SurveyAdmin(SafeDeleteAdminMixin, admin.ModelAdmin):
    change_form_template = 'admin/surveys/survey/change_form.html'
    inlines = [QuestionInline]
    # Level isn't used any more (one survey per category), so it isn't shown.
    list_display = ('name', 'category', 'get_country', 'question_count', 'is_active', 'created_at')
    list_filter = ('category__country', 'is_active', 'created_at')
    search_fields = ('name', 'description', 'category__name')
    list_editable = ('is_active',)
    list_select_related = ('category', 'category__country')
    list_per_page = 20
    save_on_top = True
    date_hierarchy = 'created_at'
    filter_horizontal = ('questions',)
    fieldsets = (
        (None, {
            'fields': ('name', 'description', 'category', 'is_active')
        }),
    )
    
    def formfield_for_dbfield(self, db_field, **kwargs):
        if db_field.name == 'level':
            kwargs['widget'] = forms.Select(choices=[(i, f'Level {i}') for i in range(1, 11)])
        return super().formfield_for_dbfield(db_field, **kwargs)
    
    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related('questions')
    
    def get_country(self, obj):
        return obj.category.country if obj.category and hasattr(obj.category, 'country') else None
    get_country.short_description = 'Country'
    get_country.admin_order_field = 'category__country'
    
    def question_count(self, obj):
        count = obj.questions.count()
        return format_html('<a href="{}?survey__id__exact={}">{}</a>', 
                          reverse('admin:surveys_question_changelist'), 
                          obj.id, 
                          count)
    question_count.short_description = 'Questions'
    question_count.admin_order_field = 'questions_count'
    
    def get_urls(self):
        urls = super().get_urls()
        custom_urls = [
            path(
                '<int:survey_id>/questions/', 
                self.admin_site.admin_view(self.view_questions),
                name='survey-questions',
            ),
        ]
        return custom_urls + urls

    def change_view(self, request, object_id, form_url='', extra_context=None):
        extra_context = extra_context or {}
        # Provide URL for the dedicated question-ordering view (if needed)
        url = reverse('admin:survey-questions', args=[object_id])
        if request.GET:
            query = request.GET.urlencode()
            if query:
                url = f"{url}?{query}"
        extra_context['question_order_url'] = url

        # Provide question list for inline ordering directly on the survey change form
        survey = self.get_object(request, object_id)
        if survey:
            extra_context['questions_for_reorder'] = survey.questions.all().order_by('order', 'id')

        return super().change_view(request, object_id, form_url, extra_context=extra_context)

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)

        # Persist question order from the survey change form
        order_data = request.POST.get('question_order', '')
        if order_data:
            try:
                order_list = [int(x) for x in order_data.split(',') if x]
                for idx, qid in enumerate(order_list, 1):
                    Question.objects.filter(pk=qid, surveys=obj).update(order=idx)
            except ValueError:
                pass
    
    def view_questions(self, request, survey_id):
        """
        Custom view to display questions for a specific survey
        """
        from django.shortcuts import get_object_or_404
        from django.contrib import messages
        from django.http import HttpResponseRedirect
        from django.urls import reverse
        
        survey = get_object_or_404(Survey, pk=survey_id)
        
        if request.method == 'POST':
            # Handle question reordering
            order_data = request.POST.get('question_order', '')
            if order_data:
                try:
                    order_mapping = {}
                    for idx, question_id in enumerate(order_data.split(','), 1):
                        order_mapping[int(question_id)] = idx
                    
                    # Update the order for each question
                    for question in survey.questions.all():
                        if question.id in order_mapping:
                            question.order = order_mapping[question.id]
                            question.save(update_fields=['order'])
                    
                    messages.success(request, 'Question order updated successfully.')
                except Exception as e:
                    messages.error(request, f'Error updating question order: {str(e)}')
            
            return HttpResponseRedirect(request.path)
        
        # Get questions ordered by their order field
        questions = survey.questions.order_by('order')
        
        context = dict(
            self.admin_site.each_context(request),
            title=f'Questions for {survey.name}',
            survey=survey,
            questions=questions,
            opts=Survey._meta,
            has_add_permission=True,
            has_change_permission=True,
            has_delete_permission=True,
            has_view_permission=True,
        )
        
        return TemplateResponse(
            request,
            'admin/surveys/survey/view_questions.html',
            context,
        )
    
    def response_change(self, request, obj):
        """
        Handle the response after the 'Save' button is pressed.
        """
        if "_add_questions" in request.POST:
            # Redirect to the questions management page
            return HttpResponseRedirect(
                reverse("admin:survey-questions", args=[obj.id])
            )
        return super().response_change(request, obj)

def format_duration(seconds):
    """1h 02m / 32m 10s / 45s."""
    seconds = int(seconds or 0)
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f'{hours}h {minutes:02d}m'
    if minutes:
        return f'{minutes}m {secs:02d}s'
    return f'{secs}s'


def answer_text(answer):
    """What the user answered, as one readable line (choices, typed 'Other' text, rating)."""
    if answer is None:
        return ''
    parts = [c.choice_text for c in answer.selected_choices.all()]
    if answer.question.question_type in ('single_choice', 'multiple_choice'):
        if answer.text_answer:
            parts.append(f'Other: {answer.text_answer}')
    elif answer.question.question_type == 'rating':
        parts.append(str(answer.rating_value or ''))
    elif answer.text_answer:
        parts.append(answer.text_answer)
    return ', '.join(p for p in parts if p)


class ResponseStatusFilter(admin.SimpleListFilter):
    title = 'status'
    parameter_name = 'status'

    def lookups(self, request, model_admin):
        return (('completed', 'Completed'), ('in_progress', 'In progress'))

    def queryset(self, request, queryset):
        if self.value() == 'completed':
            return queryset.filter(completed_at__isnull=False)
        if self.value() == 'in_progress':
            return queryset.filter(completed_at__isnull=True)
        return queryset


class ResponseCountryFilter(admin.SimpleListFilter):
    title = 'country'
    parameter_name = 'country'

    def lookups(self, request, model_admin):
        countries = Country.objects.filter(id__in=SurveyCategory.objects.values('country_id')).order_by('name')
        return [(c.id, c.name) for c in countries]

    def queryset(self, request, queryset):
        if self.value():
            return queryset.filter(survey__category__country_id=self.value())
        return queryset


class ResponseCategoryFilter(admin.SimpleListFilter):
    """Category by name (the same category exists once per country)."""
    title = 'survey category'
    parameter_name = 'category'

    def lookups(self, request, model_admin):
        names = SurveyCategory.objects.order_by('name').values_list('name', flat=True).distinct()
        return [(n, n) for n in names]

    def queryset(self, request, queryset):
        if self.value():
            return queryset.filter(survey__category__name=self.value())
        return queryset


class SurveyResponseAdmin(SafeDeleteAdminMixin, admin.ModelAdmin):
    """Who took which survey, how far they got, how long it took and what they answered."""
    list_display = ('respondent', 'country', 'category', 'status_badge', 'progress', 'time_taken',
                    'started', 'completed', 'reward')
    list_display_links = ('respondent',)
    list_filter = (ResponseStatusFilter, ResponseCountryFilter, ResponseCategoryFilter, 'completed_at', 'started_at')
    search_fields = ('user__username', 'user__email', 'user__first_name', 'user__last_name',
                     'survey__name', 'survey__category__name')
    date_hierarchy = 'started_at'
    ordering = ('-started_at',)
    list_per_page = 50
    actions = ['export_csv']

    def get_queryset(self, request):
        answered = Answer.objects.filter(response=OuterRef('pk')).values('response').annotate(n=Count('id')).values('n')
        total = Question.surveys.through.objects.filter(survey=OuterRef('survey')).values('survey') \
            .annotate(n=Count('id')).values('n')
        return (super().get_queryset(request)
                .select_related('user', 'survey__category__country', 'reward_transaction')
                .annotate(answered_count=Coalesce(Subquery(answered, output_field=models.IntegerField()), Value(0)),
                          question_count=Coalesce(Subquery(total, output_field=models.IntegerField()), Value(0))))

    def lookup_allowed(self, lookup, value):
        if lookup in ('user__id__exact', 'survey__id__exact'):        # links from the user and survey pages
            return True
        return super().lookup_allowed(lookup, value)

    def has_add_permission(self, request):
        return False

    def changelist_view(self, request, extra_context=None):
        extra_context = {**(extra_context or {}), 'title': 'Survey responses',
                         'subtitle': 'Who took which survey, how far they got and how long it took.'}
        return super().changelist_view(request, extra_context)

    # columns -------------------------------------------------------------
    @admin.display(description='Respondent', ordering='user__email')
    def respondent(self, obj):
        name = obj.user.get_full_name() or obj.user.username
        return format_html('<strong>{}</strong><span class="sd-sub">{}</span>', name, obj.user.email)

    @admin.display(description='Country', ordering='survey__category__country__name')
    def country(self, obj):
        return getattr(obj.survey.category.country, 'name', '-')

    @admin.display(description='Survey category', ordering='survey__category__name')
    def category(self, obj):
        return obj.survey.category.name

    @admin.display(description='Status', ordering='completed_at')
    def status_badge(self, obj):
        if obj.completed_at:
            return format_html('<span class="sd-badge sd-badge-success">Completed</span>')
        return format_html('<span class="sd-badge sd-badge-warning">In progress</span>')

    @admin.display(description='Progress', ordering='answered_count')
    def progress(self, obj):
        total = obj.question_count or 0
        done = min(obj.answered_count or 0, total) if total else obj.answered_count or 0
        percent = int(done * 100 / total) if total else 0
        return format_html(
            '<div class="sd-progress" title="{} of {} questions"><span style="width:{}%"></span></div>'
            '<span class="sd-sub">{} / {} questions</span>', done, total, percent, done, total)

    @admin.display(description='Time taken', ordering='time_spent_seconds')
    def time_taken(self, obj):
        text = format_duration(obj.time_spent_seconds)
        if not obj.completed_at:
            return format_html('{}<span class="sd-sub">so far</span>', text)
        return text

    @staticmethod
    def _when(value):
        if not value:
            return format_html('<span class="sd-muted">-</span>')
        local = timezone.localtime(value)
        return format_html('<span class="sd-nowrap">{}</span><span class="sd-sub">{}</span>',
                           local.strftime('%d %b %Y'), local.strftime('%H:%M'))

    @admin.display(description='Started', ordering='started_at')
    def started(self, obj):
        return self._when(obj.started_at)

    @admin.display(description='Completed', ordering='completed_at')
    def completed(self, obj):
        return self._when(obj.completed_at)

    @admin.display(description='Reward')
    def reward(self, obj):
        transaction = getattr(obj, 'reward_transaction', None)
        return transaction.amount_display if transaction else '-'

    # export --------------------------------------------------------------
    @admin.action(description='Export selected responses to CSV')
    def export_csv(self, request, queryset):
        import csv
        from django.http import HttpResponse
        response = HttpResponse(content_type='text/csv')
        response['Content-Disposition'] = f'attachment; filename="survey-responses-{timezone.now():%Y%m%d-%H%M}.csv"'
        writer = csv.writer(response)
        writer.writerow(['Name', 'Email', 'Country', 'Survey category', 'Status', 'Questions answered',
                         'Questions in survey', 'Time taken', 'Time taken (seconds)', 'Started', 'Completed', 'Reward',
                         'Attempts', 'Attempt breakdown'])
        from .survey_progress import response_attempts
        for obj in self.get_queryset(request).filter(pk__in=queryset.values('pk')):
            writer.writerow([
                obj.user.get_full_name(), obj.user.email, getattr(obj.survey.category.country, 'name', ''),
                obj.survey.category.name, 'Completed' if obj.completed_at else 'In progress',
                obj.answered_count, obj.question_count, format_duration(obj.time_spent_seconds), obj.time_spent_seconds,
                timezone.localtime(obj.started_at).strftime('%Y-%m-%d %H:%M'),
                timezone.localtime(obj.completed_at).strftime('%Y-%m-%d %H:%M') if obj.completed_at else '',
                self.reward(obj) if self.reward(obj) != '-' else '',
                len(attempts := response_attempts(obj)),
                '; '.join(f"{a['number']}: {a['first']}-{a['last']} {format_duration(a['seconds'])}" for a in attempts),
            ])
        return response

    # detail page ---------------------------------------------------------
    def change_view(self, request, object_id, form_url='', extra_context=None):
        """A read-only report of one response: summary, then every question and answer."""
        obj = self.get_object(request, object_id)
        if obj is None:
            return self._get_obj_does_not_exist_redirect(request, self.opts, object_id)
        from .survey_progress import question_parts, screening_question_ids, survey_part_count
        questions = list(obj.survey.questions.order_by('order', 'id'))
        parts = question_parts(questions, screening_question_ids(questions))
        answers = {a.question_id: a for a in obj.answers.select_related('question').prefetch_related('selected_choices')}
        rows, number = [], 0
        for question, part in zip(questions, parts):
            if part:
                number += 1
            answer = answers.get(question.id)
            if question.topic:
                title, rest = question.topic, question.question_text
            else:
                title, _, rest = question.question_text.partition('\n')
            rows.append({
                'label': f'Q{number}' if part else 'Screening',
                'part': part,
                'title': title,
                'text': rest,
                'answer': answer_text(answer),
                'answered': answer is not None,
                'untruthful': answer is not None and answer.selected_choices.filter(is_disqualifying=True).exists(),
            })
        from .survey_progress import response_attempts
        attempts = response_attempts(obj, questions)
        for attempt in attempts:
            attempt['time'] = format_duration(attempt['seconds'])
        suspension = SurveySuspension.objects.filter(user=obj.user).order_by('-suspended_at').first()
        context = {
            **self.admin_site.each_context(request),
            'opts': self.opts,
            'title': f'{obj.user.get_full_name() or obj.user.email} · {obj.survey.category.name}',
            'original': obj,
            'response': obj,
            'rows': rows,
            'answered': len(answers),
            'total': len(questions),
            'percent': int(len(answers) * 100 / len(questions)) if questions else 0,
            'time_taken': format_duration(obj.time_spent_seconds),
            'reward': self.reward(obj),
            'parts_total': max(parts) or survey_part_count(),
            'current_part': next((p for q, p in zip(questions, parts) if q.id not in answers), None),
            'user_admin_url': reverse(f'{self.admin_site.name}:auth_user_change', args=[obj.user_id]),
            'user_responses_url': reverse(f'{self.admin_site.name}:surveys_surveyresponse_changelist')
                                  + f'?user__id__exact={obj.user_id}',
            'delete_url': reverse(f'{self.admin_site.name}:surveys_surveyresponse_delete', args=[obj.pk]),
            'suspension': suspension,
            'attempts': attempts,
            'attempts_total': format_duration(sum(a['seconds'] for a in attempts)),
            'has_delete_permission': self.has_delete_permission(request, obj),
        }
        return TemplateResponse(request, 'admin/surveys/surveyresponse/report.html', context)


class LuckyDrawEntryAdmin(SafeDeleteAdminMixin, admin.ModelAdmin):
    list_display = (
        'user', 'draw_type', 'source_title', 'created_at', 'is_winner',
        'guessed_number', 'winning_number', 'prize',
        'surveys_at_play', 'polls_at_play'
    )
    list_filter = ('draw_type', 'is_winner', 'created_at', 'survey', 'poll')
    search_fields = (
        'user__username', 'user__email', 'prize',
        'survey__name', 'poll__title'
    )
    readonly_fields = (
        'user', 'draw_type', 'survey', 'poll', 'created_at', 'is_winner',
        'guessed_number', 'winning_number', 'prize',
        'surveys_at_play', 'polls_at_play'
    )
    list_select_related = ('user', 'survey', 'poll')
    list_per_page = 20
    date_hierarchy = 'created_at'

    def source_title(self, obj):
        if obj.draw_type == LuckyDrawEntry.DRAW_TYPE_POLL:
            return obj.poll.title if obj.poll else '-'
        return obj.survey.name if obj.survey else '-'
    source_title.short_description = 'Poll / Survey'
    
    def has_add_permission(self, request):
        # Disable adding entries through admin since they should be created by the system
        return False

class EmailVerificationAdmin(SafeDeleteAdminMixin, admin.ModelAdmin):
    list_display = ('user', 'email', 'is_verified', 'created_at', 'expires_at', 'verified_at', 'token_preview')
    list_filter = ('is_verified', 'created_at', 'expires_at')
    search_fields = ('user__username', 'user__email', 'email')
    readonly_fields = ('token', 'created_at', 'expires_at', 'verified_at')
    list_per_page = 20
    date_hierarchy = 'created_at'
    
    fieldsets = (
        (None, {
            'fields': ('user', 'email', 'token')
        }),
        ('Status', {
            'fields': ('is_verified', 'verified_at')
        }),
        ('Dates', {
            'fields': ('created_at', 'expires_at'),
            'classes': ('collapse',)
        }),
    )
    
    def has_add_permission(self, request):
        # Disable adding verification tokens through admin
        return False
    
    def token_preview(self, obj):
        """Show a truncated version of the token"""
        if obj.token:
            return f"{obj.token[:16]}..." if len(obj.token) > 16 else obj.token
        return "-"
    token_preview.short_description = 'Token Preview'
    
    def is_valid_token(self, obj):
        """Display if token is still valid"""
        if obj.is_verified:
            return "Verified ✓"
        return "Valid" if obj.is_valid() else "Expired ✗"
    is_valid_token.short_description = 'Token Status'

# Create custom admin site instance
survey_admin_site = SurveyAdminSite(name='survey_admin')

# Unregister the default User and Group admins if they're already registered
if admin.site.is_registered(User):
    admin.site.unregister(User)
if admin.site.is_registered(Group):
    admin.site.unregister(Group)

# Unregister from our custom admin site if needed
if User in survey_admin_site._registry:
    survey_admin_site.unregister(User)
if Group in survey_admin_site._registry:
    survey_admin_site.unregister(Group)

class SurveyCategoryAdminForm(forms.ModelForm):
    class Meta:
        model = SurveyCategory
        fields = '__all__'
        widgets = {
            'description': CKEditorWidget(),
        }
        widgets = {
            'description': CKEditorWidget(),
        }

class SurveyCategoryAdmin(SafeDeleteAdminMixin, admin.ModelAdmin):
    form = SurveyCategoryAdminForm
    list_display = ('name', 'country', 'image_preview', 'responses_collected', 'survey_count', 'order', 'created_at')
    list_filter = ('country', 'parent', 'created_at')
    search_fields = ('name', 'description', 'slug', 'country__name')
    list_editable = ('order',)
    list_per_page = 20
    save_on_top = True
    prepopulated_fields = {'slug': ('name',)}
    readonly_fields = ('image_preview', 'created_at', 'updated_at')
    fieldsets = (
            (None, {
                'fields': ('name', 'slug', 'country', 'parent', 'order', 'description')
            }),
            ('Image', {
                'fields': ('image', 'image_preview'),
                'classes': ('collapse',)
            }),
            ('Metadata', {
                'fields': ('created_at', 'updated_at'),
                'classes': ('collapse',)
            }),
        )  
    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related('surveys')
    
    def survey_count(self, obj):
        return obj.surveys.count()
    survey_count.short_description = 'Surveys'

    @admin.display(description='Responses this month')
    def responses_collected(self, obj):
        """This month's responses against the country's monthly sample cap (Nigeria: unlimited)."""
        from .survey_progress import category_sample_status
        survey = obj.surveys.first()
        from urllib.parse import urlencode
        url = reverse(f'{self.admin_site.name}:surveys_surveyresponse_changelist') + '?' + urlencode(
            {'category': obj.name, 'country': obj.country_id or ''})
        if survey is None:
            return format_html('<span class="sd-sub">no survey</span>')
        status = category_sample_status(survey)
        done, open_, cap = status['completed'], status['in_progress'], status['cap']
        if cap is None:
            return format_html('<a href="{}"><strong>{}</strong></a><span class="sd-sub">no limit &middot; {} in progress</span>',
                               url, done, open_)
        full = done >= cap
        reopens = status['reopens_on']
        return format_html('<a href="{}"><strong>{} / {}</strong></a> <span class="sd-badge {}">{}</span>'
                           '<span class="sd-sub">{} in progress{}</span>', url, done, cap,
                           'sd-badge-danger' if full else 'sd-badge-success', 'Full' if full else 'Open', open_,
                           f' · opens {reopens.day} {reopens.strftime("%b")}' if full else '')
    
    def image_preview(self, obj):
        if obj.image:
            from django.utils.html import format_html
            return format_html('<img src="{}" style="max-height: 100px;" />', obj.image.url)
        return "No image"
    image_preview.short_description = 'Preview'
    
    def save_model(self, request, obj, form, change):
        if not obj.slug:  # Only set slug if it's not already set
            obj.slug = obj._meta.model.objects.make_slug(obj.name)
        super().save_model(request, obj, form, change)
    
    def get_form(self, request, obj=None, **kwargs):
        form = super().get_form(request, obj, **kwargs)
        # Limit parent choices to exclude self and its descendants
        if obj:
            form.base_fields['parent'].queryset = SurveyCategory.objects.exclude(
                id__in=self.get_descendant_ids(obj)
            )
        return form
    
    def get_descendant_ids(self, category, id_list=None):
        if id_list is None:
            id_list = []
        id_list.append(category.id)
        for child in category.children.all():
            self.get_descendant_ids(child, id_list)
        return id_list


class JournalCategoryAdmin(admin.ModelAdmin):
    list_display = ('name', 'slug', 'order', 'image_preview', 'post_count', 'created_at')
    search_fields = ('name', 'slug')
    list_editable = ('order',)
    list_per_page = 20
    save_on_top = True
    prepopulated_fields = {'slug': ('name',)}
    readonly_fields = ('image_preview', 'created_at', 'updated_at')
    fieldsets = (
        (None, {
            'fields': ('name', 'slug', 'order')
        }),
        ('Image', {
            'fields': ('image', 'image_preview'),
            'classes': ('collapse',)
        }),
        ('Metadata', {
            'fields': ('created_at', 'updated_at'),
            'classes': ('collapse',)
        }),
    )

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related('journal_posts')

    def post_count(self, obj):
        return obj.journal_posts.count()
    post_count.short_description = 'Posts'

    def image_preview(self, obj):
        if obj.image:
            return format_html('<img src="{}" style="max-height: 100px;" />', obj.image.url)
        return "No image"
    image_preview.short_description = 'Preview'

    def save_model(self, request, obj, form, change):
        if not obj.slug:
            obj.slug = obj._meta.model.make_slug(obj.name, obj)
        super().save_model(request, obj, form, change)


class JournalPostAdminForm(forms.ModelForm):
    class Meta:
        model = JournalPost
        fields = '__all__'
        widgets = {
            'content': CKEditorUploadingWidget(config_name='journal'),
        }


class JournalPostAdmin(SafeDeleteAdminMixin, admin.ModelAdmin):
    form = JournalPostAdminForm
    list_display = ('title', 'slug', 'category', 'author', 'is_published', 'published_at', 'image_preview')
    list_filter = ('is_published', 'category', 'published_at')
    search_fields = ('title', 'excerpt', 'content', 'author')
    list_editable = ('is_published',)
    list_per_page = 20
    save_on_top = True
    prepopulated_fields = {'slug': ('title',)}
    readonly_fields = ('image_preview', 'created_at', 'updated_at')
    fieldsets = (
        (None, {
            'fields': ('title', 'slug', 'category', 'author', 'is_published', 'published_at', 'excerpt', 'content')
        }),
        ('Featured Image', {
            'fields': ('featured_image', 'image_preview'),
            'classes': ('collapse',)
        }),
        ('Metadata', {
            'fields': ('created_at', 'updated_at'),
            'classes': ('collapse',)
        }),
    )

    def image_preview(self, obj):
        if obj.featured_image:
            return format_html('<img src="{}" style="max-height: 100px;" />', obj.featured_image.url)
        return "No image"
    image_preview.short_description = 'Preview'

    def save_model(self, request, obj, form, change):
        if not obj.slug:
            obj.slug = obj._meta.model.make_slug(obj.title, obj)
        super().save_model(request, obj, form, change)


class PrivacyPolicyAdminForm(forms.ModelForm):
    class Meta:
        model = PrivacyPolicy
        fields = '__all__'
        widgets = {
            'content': CKEditorWidget(),
        }


class PrivacyPolicyAdmin(admin.ModelAdmin):
    """Singleton admin — only one Privacy Policy record can exist and it cannot be deleted."""
    form = PrivacyPolicyAdminForm
    list_display = ('title', 'updated_at')
    readonly_fields = ('updated_at',)
    save_on_top = True

    def has_add_permission(self, request):
        return not PrivacyPolicy.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        policy = PrivacyPolicy.objects.first()
        if policy:
            url = reverse(f'{self.admin_site.name}:surveys_privacypolicy_change', args=[policy.pk])
            return HttpResponseRedirect(url)
        return super().changelist_view(request, extra_context)


class AboutUsAdminForm(forms.ModelForm):
    class Meta:
        model = AboutUs
        fields = '__all__'
        widgets = {
            'content': CKEditorWidget(),
        }


class AboutUsAdmin(admin.ModelAdmin):
    """Singleton admin — only one About Us record can exist and it cannot be deleted."""
    form = AboutUsAdminForm
    list_display = ('title', 'updated_at')
    readonly_fields = ('updated_at',)
    save_on_top = True

    def has_add_permission(self, request):
        return not AboutUs.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        about = AboutUs.objects.first()
        if about:
            url = reverse(f'{self.admin_site.name}:surveys_aboutus_change', args=[about.pk])
            return HttpResponseRedirect(url)
        return super().changelist_view(request, extra_context)


# Custom User Admin
class UserProfileInline(admin.StackedInline):
    model = UserProfile
    can_delete = False
    verbose_name_plural = 'Profile'
    fk_name = 'user'

class CustomUserAdmin(SafeDeleteAdminMixin, BaseUserAdmin):
    inlines = (UserProfileInline,)
    list_display = ('member', 'country', 'surveys', 'wallet', 'account_status', 'joined')
    list_display_links = ('member',)
    list_filter = ('is_active', 'groups', 'date_joined', 'profile__country')
    list_per_page = 50
    search_fields = ('username', 'first_name', 'last_name', 'email')
    ordering = ('-date_joined',)
    filter_horizontal = ('groups', 'user_permissions',)

    def country(self, obj):
        if hasattr(obj, 'profile') and obj.profile and obj.profile.country:
            return obj.profile.country
        return None
    country.short_description = 'Country'
    country.admin_order_field = 'profile__country'

    def wallet(self, obj):
        if hasattr(obj, 'profile') and obj.profile:
            return obj.profile.wallet_display
        return '-'
    wallet.short_description = 'Wallet'

    @admin.display(description='Suspended until', ordering='profile__suspended_until')
    def suspended_until(self, obj):
        profile = getattr(obj, 'profile', None)
        return profile.suspended_until if profile and profile.is_suspended else '-'

    @admin.display(description='User', ordering='email')
    def member(self, obj):
        name = obj.get_full_name() or obj.username
        return format_html('<strong>{}</strong><span class="sd-sub">{}</span>', name, obj.email)

    @admin.display(description='Joined', ordering='date_joined')
    def joined(self, obj):
        local = timezone.localtime(obj.date_joined)
        return format_html('<span class="sd-nowrap">{}</span><span class="sd-sub">{}</span>',
                           local.strftime('%d %b %Y'), local.strftime('%H:%M'))

    @admin.display(description='Surveys', ordering='surveys_completed')
    def surveys(self, obj):
        url = reverse(f'{self.admin_site.name}:surveys_surveyresponse_changelist') + f'?user__id__exact={obj.pk}'
        if not obj.surveys_completed and not obj.surveys_in_progress:
            return format_html('<span class="sd-muted">None yet</span>')
        return format_html(
            '<a href="{}"><strong>{}</strong> completed</a><span class="sd-sub">{} in progress</span>',
            url, obj.surveys_completed, obj.surveys_in_progress)

    @admin.display(description='Status', ordering='profile__suspended_until')
    def account_status(self, obj):
        profile = getattr(obj, 'profile', None)
        if profile and profile.is_suspended:
            return format_html('<span class="sd-badge sd-badge-danger">Suspended</span>'
                               '<span class="sd-sub">until {}</span>',
                               timezone.localtime(profile.suspended_until).strftime('%d %b %Y'))
        if not obj.is_active:
            return format_html('<span class="sd-badge sd-badge-muted">Inactive</span>')
        return format_html('<span class="sd-badge sd-badge-success">Active</span>')

    # Only show non-staff users in the admin
    def get_queryset(self, request):
        qs = super().get_queryset(request)
        # Prefetch profile + country to avoid N+1 queries
        qs = qs.select_related('profile__country').annotate(
            surveys_completed=Count('survey_responses', filter=Q(survey_responses__completed_at__isnull=False), distinct=True),
            surveys_in_progress=Count('survey_responses', filter=Q(survey_responses__completed_at__isnull=True), distinct=True),
        )
        return qs.filter(is_staff=False, is_superuser=False)

    # Fields shown when adding users
    add_fieldsets = (
        (None, {
            'classes': ('wide',),
            'fields': ('username', 'email', 'password1', 'password2'),
        }),
    )

    fieldsets = (
        (None, {'fields': ('username', 'password')}),
        (_('Personal info'), {'fields': ('first_name', 'last_name', 'email')}),
        (_('Permissions'), {
            'fields': ('is_active', 'is_staff', 'is_superuser', 'groups', 'user_permissions'),
        }),
        (_('Important dates'), {'fields': ('last_login', 'date_joined')}),
    )

    def get_inline_instances(self, request, obj=None):
        if not obj:
            return []
        return super().get_inline_instances(request, obj)

class DefaultModelAdmin(SafeDeleteAdminMixin, admin.ModelAdmin):
    """Default admin with delete link support."""
    pass

class AdvertTargetingForm(forms.ModelForm):
    """Shared targeting rules for the Advertiser / Direct Marketing forms.

    The country list is limited to countries that actually have surveys, and
    the category list is limited to the chosen country's categories (the
    dropdown is repopulated by advert-targeting.js as the country changes).
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.fields['countries'].queryset = (
            Country.objects
            .filter(categories__surveys__isnull=False)
            .distinct()
            .order_by('name')
        )
        self.fields['countries'].widget.attrs.update({'size': 6})
        self.fields['categories'].widget.attrs.update({'size': 12})

        # Categories are scoped to whichever countries are currently selected.
        country_ids = self._selected_country_ids()
        if country_ids:
            self.fields['categories'].queryset = (
                SurveyCategory.objects
                .filter(country_id__in=country_ids)
                .order_by('country__name', 'name')
            )
        else:
            # Nothing to choose from until at least one country is picked.
            self.fields['categories'].queryset = SurveyCategory.objects.none()

    def _selected_country_ids(self):
        """Country ids from the submitted data, or the saved advert."""
        if self.data:
            submitted = self.data.getlist('countries') if hasattr(self.data, 'getlist') else self.data.get('countries')
            if submitted:
                return [c for c in (submitted if isinstance(submitted, list) else [submitted]) if c]
        if self.instance and self.instance.pk:
            return list(self.instance.countries.values_list('pk', flat=True))
        initial = self.initial.get('countries')
        if initial:
            return [getattr(c, 'pk', c) for c in initial]
        return []

    def clean(self):
        cleaned_data = super().clean()
        countries = cleaned_data.get('countries')
        categories = cleaned_data.get('categories')
        if categories and countries:
            country_ids = {c.pk for c in countries}
            stray = [c.name for c in categories if c.country_id not in country_ids]
            if stray:
                self.add_error(
                    'categories',
                    'These categories do not belong to the selected countries: '
                    + ', '.join(stray),
                )
        return cleaned_data


class AdvertTargetingAdminMixin:
    """Adds the country-then-category AJAX endpoint used by both advert admins."""

    class Media:
        js = ('surveys/js/advert-targeting.js',)

    def get_urls(self):
        urls = super().get_urls()
        custom_urls = [
            path(
                'get-categories/',
                self.admin_site.admin_view(self.get_categories),
                name=f'{self.model._meta.model_name}_get_categories',
            ),
        ]
        return custom_urls + urls

    def get_categories(self, request):
        """Survey categories for the selected countries, for the chained list.

        Accepts one or more `country_id` params, since several countries can be
        targeted at once.
        """
        country_ids = [cid for cid in request.GET.getlist('country_id') if cid.isdigit()]
        if not country_ids:
            return JsonResponse([], safe=False)
        categories = (
            SurveyCategory.objects
            .filter(country_id__in=country_ids)
            .select_related('country')
            .order_by('country__name', 'name')
        )
        return JsonResponse(
            [{'id': c.id, 'name': f'{c.country.name} - {c.name}'} for c in categories],
            safe=False,
        )


class AdvertiserForm(AdvertTargetingForm):
    class Meta:
        model = Advertiser
        fields = '__all__'


class DirectMarketingForm(AdvertTargetingForm):
    class Meta:
        model = DirectMarketing
        fields = '__all__'


class AdvertiserAdmin(AdvertTargetingAdminMixin, SafeDeleteAdminMixin, admin.ModelAdmin):
    """Full add / edit / delete for the adverts shown in the survey ad slot."""
    form = AdvertiserForm
    list_display = ('name', 'target_countries', 'target_categories', 'is_active', 'image_preview', 'link', 'updated_at')
    list_filter = ('is_active', 'countries', 'categories')
    search_fields = ('name', 'description', 'url')
    list_editable = ('is_active',)
    list_per_page = 25
    save_on_top = True
    readonly_fields = ('image_preview', 'created_at', 'updated_at')
    fieldsets = (
        (None, {
            'fields': ('name', 'url', 'description', 'is_active')
        }),
        ('Advert Image', {
            'fields': ('image', 'image_preview'),
        }),
        ('Targeting', {
            'fields': ('countries', 'categories'),
            'description': (
                'Pick countries first - only countries that have surveys are listed - '
                'then the category list fills with those countries\' survey categories. '
                'Use "Select all" to pick every one, or "Clear" to leave a field empty, '
                'which targets everything including countries or categories added later. '
                'When several adverts match a survey, one is picked at random.'
            ),
        }),
        ('Metadata', {
            'fields': ('created_at', 'updated_at'),
            'classes': ('collapse',)
        }),
    )

    def target_countries(self, obj):
        names = [c.name for c in obj.countries.all()]
        return ', '.join(names) if names else 'All countries'
    target_countries.short_description = 'Countries'

    def target_categories(self, obj):
        names = [c.name for c in obj.categories.all()]
        if not names:
            return 'All categories'
        if len(names) > 3:
            return f"{', '.join(names[:3])} +{len(names) - 3} more"
        return ', '.join(names)
    target_categories.short_description = 'Categories'

    def image_preview(self, obj):
        if obj.image:
            return format_html('<img src="{}" style="max-height: 80px;" />', obj.image.url)
        return 'No image'
    image_preview.short_description = 'Preview'

    def link(self, obj):
        if obj.url:
            return format_html('<a href="{}" target="_blank" rel="noopener">Open</a>', obj.url)
        return '-'
    link.short_description = 'Link'


class DirectMarketingAdmin(AdvertTargetingAdminMixin, SafeDeleteAdminMixin, admin.ModelAdmin):
    """Full add / edit / delete for the home page banner slider adverts."""
    form = DirectMarketingForm
    list_display = ('name', 'target_countries', 'target_categories', 'is_active', 'image_preview', 'link', 'updated_at')
    list_filter = ('is_active', 'countries', 'categories')
    search_fields = ('name', 'description', 'url')
    list_editable = ('is_active',)
    list_per_page = 25
    save_on_top = True
    readonly_fields = ('image_preview', 'created_at', 'updated_at')
    fieldsets = (
        (None, {
            'fields': ('name', 'url', 'description', 'is_active')
        }),
        ('Advert Image', {
            'fields': ('image', 'image_preview'),
            'description': 'Shown in the sliding panel on the home page banner.',
        }),
        ('Targeting', {
            'fields': ('countries', 'categories'),
            'description': (
                'Pick countries first - only countries that have surveys are listed - '
                'then the category list fills with those countries\' survey categories. '
                'Use "Select all" to pick every one, or "Clear" to leave countries empty, '
                'which shows the advert to everyone including signed-out visitors - the '
                'usual choice for the home page, since signed-out visitors have no country '
                'to match on. All matching adverts are shuffled into a random slide order '
                'on every page load.'
            ),
        }),
        ('Metadata', {
            'fields': ('created_at', 'updated_at'),
            'classes': ('collapse',)
        }),
    )

    def target_countries(self, obj):
        names = [c.name for c in obj.countries.all()]
        return ', '.join(names) if names else 'All countries'
    target_countries.short_description = 'Countries'

    def target_categories(self, obj):
        names = [c.name for c in obj.categories.all()]
        if not names:
            return 'All categories'
        if len(names) > 3:
            return f"{', '.join(names[:3])} +{len(names) - 3} more"
        return ', '.join(names)
    target_categories.short_description = 'Categories'

    def image_preview(self, obj):
        if obj.image:
            return format_html('<img src="{}" style="max-height: 80px;" />', obj.image.url)
        return 'No image'
    image_preview.short_description = 'Preview'

    def link(self, obj):
        if obj.url:
            return format_html('<a href="{}" target="_blank" rel="noopener">Open</a>', obj.url)
        return '-'
    link.short_description = 'Link'


# Register models with the custom admin site
survey_admin_site.register(User, CustomUserAdmin)
survey_admin_site.register(Group, GroupAdmin)  # Using default GroupAdmin
survey_admin_site.register(Country, CountryAdmin)
survey_admin_site.register(SurveyCategory, SurveyCategoryAdmin)
survey_admin_site.register(Survey, SurveyAdmin)
survey_admin_site.register(Question, QuestionAdmin)
survey_admin_site.register(Choice, DefaultModelAdmin)
survey_admin_site.register(Poll, PollAdmin)
survey_admin_site.register(PollQuestion, PollQuestionAdmin)
survey_admin_site.register(PollChoice, DefaultModelAdmin)
survey_admin_site.register(PollResponse, PollResponseAdmin)
survey_admin_site.register(PollAnswer, DefaultModelAdmin)
survey_admin_site.register(CountryLuckyDrawConfig, CountryLuckyDrawConfigAdmin)
survey_admin_site.register(UserWallet, UserWalletAdmin)
if settings.LUCKY_DRAW_CONFIG.get('MONTHLY_DRAW_ENABLED', True):     # Monthly draw switched off: pages hidden
    survey_admin_site.register(MonthlyDrawEligibleUser, MonthlyDrawEligibleUserAdmin)
    survey_admin_site.register(MonthlyDrawNumbers, MonthlyDrawNumbersAdmin)
    survey_admin_site.register(MonthlyDrawSettlement, MonthlyDrawSettlementAdmin)
survey_admin_site.register(WalletTransaction, WalletTransactionAdmin)
survey_admin_site.register(WalletWithdrawalRequest, WalletWithdrawalRequestAdmin)
survey_admin_site.register(Charity, CharityAdmin)
survey_admin_site.register(SurveyResponse, SurveyResponseAdmin)


class SurveySuspensionAdmin(admin.ModelAdmin):
    """Why each user was suspended (an untruthful screening answer), and until when."""
    list_display = ('member', 'category_name', 'untruthful_answers', 'suspended_on', 'ends', 'status')
    list_display_links = ('member',)
    list_filter = ('suspended_at', 'category_name')
    search_fields = ('user__username', 'user__email', 'category_name', 'untruthful_options')
    list_select_related = ('user',)
    date_hierarchy = 'suspended_at'
    readonly_fields = ('user', 'survey', 'survey_name', 'category_name', 'question_text', 'selected_options',
                       'untruthful_options', 'suspended_at', 'suspended_until', 'lifted_at')
    actions = ['lift_suspensions']

    def has_add_permission(self, request):
        return False

    @admin.display(description='Untruthful answer(s)')
    def untruthful_answers(self, obj):
        return ', '.join(obj.untruthful_list)

    @admin.display(description='User', ordering='user__email')
    def member(self, obj):
        return format_html('<strong>{}</strong><span class="sd-sub">{}</span>',
                           obj.user.get_full_name() or obj.user.username, obj.user.email)

    @admin.display(description='Suspended on', ordering='suspended_at')
    def suspended_on(self, obj):
        return SurveyResponseAdmin._when(obj.suspended_at)

    @admin.display(description='Ends', ordering='suspended_until')
    def ends(self, obj):
        return SurveyResponseAdmin._when(obj.suspended_until)

    @admin.display(description='Status')
    def status(self, obj):
        if obj.lifted_at:
            return format_html('<span class="sd-badge sd-badge-info">Lifted early</span>')
        if obj.is_active:
            return format_html('<span class="sd-badge sd-badge-danger">Active</span>')
        return format_html('<span class="sd-badge sd-badge-muted">Ended</span>')

    @admin.action(description='Lift selected suspensions now')
    def lift_suspensions(self, request, queryset):
        lifted = 0
        for suspension in queryset:
            if suspension.is_active:
                suspension.lift()
                lifted += 1
        self.message_user(request, f'Lifted {lifted} suspension(s).')


survey_admin_site.register(SurveySuspension, SurveySuspensionAdmin)
survey_admin_site.register(EmailVerification, EmailVerificationAdmin)
survey_admin_site.register(Answer, DefaultModelAdmin)
survey_admin_site.register(LuckyDrawEntry, LuckyDrawEntryAdmin)
survey_admin_site.register(MilestoneAchievement, MilestoneAchievementAdmin)
survey_admin_site.register(JournalCategory, JournalCategoryAdmin)
survey_admin_site.register(JournalPost, JournalPostAdmin)
survey_admin_site.register(PrivacyPolicy, PrivacyPolicyAdmin)
survey_admin_site.register(AboutUs, AboutUsAdmin)
survey_admin_site.register(Advertiser, AdvertiserAdmin)
survey_admin_site.register(DirectMarketing, DirectMarketingAdmin)

# Register with the default admin site (only non-auth models)
admin.site.register(SurveyCategory, SurveyCategoryAdmin)
admin.site.register(Survey, SurveyAdmin)
admin.site.register(Choice, DefaultModelAdmin)
admin.site.register(Answer, DefaultModelAdmin)
admin.site.register(SurveyResponse, SurveyResponseAdmin)
admin.site.register(Poll, PollAdmin)
admin.site.register(PollQuestion, PollQuestionAdmin)
admin.site.register(PollChoice, DefaultModelAdmin)
admin.site.register(PollResponse, PollResponseAdmin)
admin.site.register(PollAnswer, DefaultModelAdmin)
admin.site.register(CountryLuckyDrawConfig, CountryLuckyDrawConfigAdmin)
admin.site.register(UserWallet, UserWalletAdmin)
if settings.LUCKY_DRAW_CONFIG.get('MONTHLY_DRAW_ENABLED', True):
    admin.site.register(MonthlyDrawEligibleUser, MonthlyDrawEligibleUserAdmin)
admin.site.register(WalletTransaction, WalletTransactionAdmin)
admin.site.register(WalletWithdrawalRequest, WalletWithdrawalRequestAdmin)
admin.site.register(Charity, CharityAdmin)
admin.site.register(LuckyDrawEntry, LuckyDrawEntryAdmin)
admin.site.register(MilestoneAchievement, MilestoneAchievementAdmin)
admin.site.register(JournalCategory, JournalCategoryAdmin)
admin.site.register(JournalPost, JournalPostAdmin)
admin.site.register(PrivacyPolicy, PrivacyPolicyAdmin)
admin.site.register(AboutUs, AboutUsAdmin)
admin.site.register(Advertiser, AdvertiserAdmin)
admin.site.register(DirectMarketing, DirectMarketingAdmin)


# ── Screening Gate questions ─────────────────────────────────────────────────────
from .models import ScreeningQuestion  # noqa: E402


class ScreeningOptionFormSet(forms.models.BaseInlineFormSet):
    """A Screening Gate needs at least two options, at least one of them untruthful."""

    def clean(self):
        super().clean()
        kept = [f for f in self.forms
                if f.cleaned_data and not f.cleaned_data.get('DELETE') and f.cleaned_data.get('choice_text')]
        if len(kept) < 2:
            raise forms.ValidationError('Add at least two answer options.')
        if not any(f.cleaned_data.get('is_disqualifying') for f in kept):
            raise forms.ValidationError(
                'Tick "Untruthful (red)" on at least one option (e.g. a made-up brand or "None of the above"). '
                'Without one, the question is not a Screening Gate.')


class ScreeningOptionInline(admin.TabularInline):
    model = Choice
    formset = ScreeningOptionFormSet
    extra = 3
    fields = ('choice_text', 'is_disqualifying')
    verbose_name = 'Answer option'
    verbose_name_plural = ('Answer options — tick "Untruthful (red)" for made-up brands and "None of the above": '
                           'picking one ends the survey and suspends the user for 7 days')

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        field = super().formfield_for_dbfield(db_field, request, **kwargs)
        if db_field.name == 'choice_text' and field is not None:
            field.label = 'Option shown to users'
        return field


class ScreeningQuestionForm(forms.ModelForm):
    survey = forms.ModelChoiceField(
        queryset=Survey.objects.select_related('category__country').order_by('category__country__name', 'name'),
        help_text='The survey this Screening Gate belongs to. Each survey has one; it is shown before Part 1.',
    )

    class Meta:
        model = ScreeningQuestion
        fields = ('survey', 'question_text', 'not_listed_label')
        labels = {'question_text': 'Question'}
        help_texts = {
            'question_text': 'E.g. "Which of the following fast food chains have you visited in the past 3 months?" '
                             'Users can tick several options.',
            'not_listed_label': 'Wording of the box for users whose answer is not listed, e.g. "fast food chain" '
                                '(shown as "Not listed? Type the name of the fast food chain you use"). '
                                'Leave empty for "brand".',
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['survey'].label_from_instance = lambda s: (
            f"{getattr(s.category.country, 'name', '-')} · {s.category.name}")
        if self.instance.pk:
            self.fields['survey'].initial = self.instance.surveys.first()

    def clean_survey(self):
        survey = self.cleaned_data['survey']
        other = Question.objects.filter(surveys=survey, order=0).exclude(pk=self.instance.pk).first()
        if other is not None:
            raise forms.ValidationError(
                f'This survey already has a Screening Gate question ("{other.question_text[:60]}"). '
                f'Edit that one instead.')
        return survey


class ScreeningQuestionAdmin(SafeDeleteAdminMixin, admin.ModelAdmin):
    """Each survey's Screening Gate: the question, its answer options and which ones are untruthful."""
    form = ScreeningQuestionForm
    inlines = [ScreeningOptionInline]
    list_display = ('gate', 'country', 'category', 'options', 'untruthful_options', 'not_listed')
    list_display_links = ('gate',)
    list_filter = (('surveys__category__country', admin.RelatedOnlyFieldListFilter),)
    search_fields = ('question_text', 'surveys__category__name', 'choices__choice_text')
    list_per_page = 50
    fieldsets = (
        (None, {
            'description': 'The Screening Gate is the first question of a survey. Users choose the one brand they '
                           'genuinely use; choosing an untruthful (red) option ends the survey and suspends their '
                           'account for 7 days. Instead of choosing, users can type a brand that is not listed.',
            'fields': ('survey', 'question_text', 'not_listed_label'),
        }),
    )

    def get_queryset(self, request):
        return (super().get_queryset(request).filter(order=0, surveys__isnull=False).distinct()
                .prefetch_related('surveys__category__country', 'choices'))

    def save_model(self, request, obj, form, change):
        obj.order = 0
        obj.question_type = 'single_choice'       # one option, or typed in the not-listed box
        obj.is_required = True
        super().save_model(request, obj, form, change)
        obj.surveys.set([form.cleaned_data['survey']])

    def _survey(self, obj):
        return next(iter(obj.surveys.all()), None)

    @admin.display(description='Screening Gate question')
    def gate(self, obj):
        return obj.question_text[:90] + ('…' if len(obj.question_text) > 90 else '')

    @admin.display(description='Country')
    def country(self, obj):
        survey = self._survey(obj)
        return getattr(survey.category.country, 'name', '-') if survey else '-'

    @admin.display(description='Survey category')
    def category(self, obj):
        survey = self._survey(obj)
        return survey.category.name if survey else '-'

    @admin.display(description='Options')
    def options(self, obj):
        return len(obj.choices.all())

    @admin.display(description='Untruthful (red) options')
    def untruthful_options(self, obj):
        reds = [c.choice_text for c in obj.choices.all() if c.is_disqualifying]
        if not reds:
            return format_html('<span class="sd-badge sd-badge-warning">None - add one</span>')
        return format_html_join(' ', '<span class="sd-badge sd-badge-danger">{}</span>', ((r,) for r in reds))

    @admin.display(description='Type-your-own box')
    def not_listed(self, obj):
        return obj.not_listed_label or format_html('<span class="sd-muted">brand (default)</span>')


survey_admin_site.register(ScreeningQuestion, ScreeningQuestionAdmin)
admin.site.register(ScreeningQuestion, ScreeningQuestionAdmin)
