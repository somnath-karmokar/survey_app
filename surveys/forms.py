from django import forms
from django.forms import ModelForm, formset_factory, BaseFormSet
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.contrib.auth.forms import UserCreationForm
from django.contrib.auth.models import User
from .models import (
    Country, Choice, SurveyResponse, Answer, LuckyDrawEntry, UserProfile,
    Question, PollResponse, PollAnswer, WalletWithdrawalRequest, Charity
)
from django.contrib.auth.forms import UserChangeForm
from django.contrib.auth import get_user_model
from django.core.files.images import get_image_dimensions
import re
import unicodedata
User = get_user_model()


# --- Withdrawal field validation helpers -------------------------------------
# Names allow the punctuation real names contain (O'Brien, Anne-Marie, J. Smith)
# but no digits or symbols; account identifiers are digits only once the
# separators people naturally type (spaces, hyphens) have been stripped.
NAME_PUNCTUATION = " .'’-"
SEPARATORS_RE = re.compile(r'[\s-]+')
# ASCII only: str.isdigit() / isalnum() also accept things like ² and Arabic-Indic numerals.
DIGITS_RE = re.compile(r'[0-9]+')
ALNUM_RE = re.compile(r'[A-Za-z0-9]+')


def _clean_name_field(value, label):
    """Letters (any alphabet, so José and Zoë work) plus the spaces, hyphens,
    apostrophes and periods used in real names. No digits or symbols."""
    value = unicodedata.normalize('NFC', (value or '').strip())
    if not value:
        return value
    if not (value[0].isalpha() and all(ch.isalpha() or ch in NAME_PUNCTUATION for ch in value)):
        raise forms.ValidationError(
            f'{label} may only contain letters, spaces, hyphens and apostrophes.'
        )
    return value


def _clean_digits_field(value, label, exact_length=None):
    """Digits only. Spaces and hyphens are stripped first (e.g. '12-34-56')."""
    if not value:
        return value
    cleaned = SEPARATORS_RE.sub('', value.strip())
    if not DIGITS_RE.fullmatch(cleaned):
        raise forms.ValidationError(f'{label} may only contain numbers.')
    if exact_length and len(cleaned) != exact_length:
        raise forms.ValidationError(f'{label} must be exactly {exact_length} digits.')
    return cleaned


class WalletWithdrawalRequestForm(forms.ModelForm):
    class Meta:
        model = WalletWithdrawalRequest
        fields = (
            'full_name', 'email', 'amount', 'country', 'payment_method',
            'paypal_email', 'bank_account_name', 'bank_name', 'bank_account_number',
            'routing_number', 'sort_code', 'iban', 'nuban_number',
            'transit_number', 'institution_number', 'gift_card_brand',
            'gift_card_email', 'charity', 'notes'
        )
        widgets = {
            # inputmode gives phones a numeric keypad; data-format/-label/-length
            # drive the page's live checks (wallet_withdrawal_form.html). They
            # mirror the clean_* methods below, which are the real enforcement.
            'full_name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Name on bank/payment account', 'title': 'Letters only', 'data-format': 'name', 'data-label': 'Full name'}),
            'email': forms.EmailInput(attrs={'class': 'form-control', 'placeholder': 'Your email address'}),
            'amount': forms.NumberInput(attrs={'class': 'form-control', 'min': '0.01', 'step': '0.01'}),
            'country': forms.Select(attrs={'class': 'form-select', 'data-withdraw-country': 'true'}),
            'payment_method': forms.Select(attrs={'class': 'form-select', 'data-payment-method': 'true'}),
            'paypal_email': forms.EmailInput(attrs={'class': 'form-control', 'placeholder': 'PayPal email address'}),
            'bank_account_name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Account holder name', 'title': 'Letters only', 'data-format': 'name', 'data-label': 'Account holder name'}),
            'bank_name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Bank name'}),
            'bank_account_number': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Account number', 'inputmode': 'numeric', 'title': 'Numbers only', 'data-format': 'digits', 'data-label': 'Account number'}),
            'routing_number': forms.TextInput(attrs={'class': 'form-control', 'placeholder': '9 digit routing number', 'inputmode': 'numeric', 'title': '9 digits', 'data-format': 'digits', 'data-label': 'Routing number', 'data-length': '9'}),
            'sort_code': forms.TextInput(attrs={'class': 'form-control', 'placeholder': '6 digit sort code', 'inputmode': 'numeric', 'title': '6 digits', 'data-format': 'digits', 'data-label': 'Sort code', 'data-length': '6'}),
            'iban': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'IBAN', 'title': 'Letters and numbers only', 'data-format': 'iban', 'data-label': 'IBAN'}),
            'nuban_number': forms.TextInput(attrs={'class': 'form-control', 'placeholder': '10 digit NUBAN', 'inputmode': 'numeric', 'title': '10 digits', 'data-format': 'digits', 'data-label': 'NUBAN account number', 'data-length': '10'}),
            'transit_number': forms.TextInput(attrs={'class': 'form-control', 'placeholder': '5 digit transit number', 'inputmode': 'numeric', 'title': '5 digits', 'data-format': 'digits', 'data-label': 'Transit number', 'data-length': '5'}),
            'institution_number': forms.TextInput(attrs={'class': 'form-control', 'placeholder': '3 digit institution number', 'inputmode': 'numeric', 'title': '3 digits', 'data-format': 'digits', 'data-label': 'Institution number', 'data-length': '3'}),
            'gift_card_brand': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Amazon, Flipkart, etc.'}),
            'gift_card_email': forms.EmailInput(attrs={'class': 'form-control', 'placeholder': 'Email for gift card delivery'}),
            'charity': forms.Select(attrs={'class': 'form-select', 'data-charity-select': 'true'}),
            'notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': 'Optional notes for admin'}),
        }

    def __init__(self, *args, **kwargs):
        self.profile = kwargs.pop('profile')
        self.is_first_withdrawal = kwargs.pop('is_first_withdrawal', False)
        super().__init__(*args, **kwargs)
        self.fields['country'].queryset = Country.objects.filter(is_active=True).order_by('name')
        self.fields['country'].empty_label = 'Select country of residence'
        # Not the username as a fallback: it's often not a name and would fail the letters-only rule untouched.
        self.fields['full_name'].initial = self.profile.user.get_full_name()
        self.fields['email'].initial = self.profile.user.email
        if self.profile.country_id:
            self.fields['country'].initial = self.profile.country_id

        # Donating to charity: offered whenever there is an active charity to choose.
        charities = Charity.objects.filter(is_active=True)
        self.fields['charity'].queryset = charities
        self.fields['charity'].empty_label = 'Select a charity'
        self.fields['charity'].required = False
        self.charity_available = charities.exists()
        method_choices = [c for c in WalletWithdrawalRequest.PAYMENT_METHOD_CHOICES
                          if self.charity_available or c[0] != WalletWithdrawalRequest.PAYMENT_METHOD_CHARITY]

        if self.is_first_withdrawal:
            # The first withdrawal can only go into a bank account (donations from the second on).
            self.fields['payment_method'].choices = [
                c for c in method_choices if c[0] == WalletWithdrawalRequest.PAYMENT_METHOD_BANK]
            self.fields['payment_method'].initial = WalletWithdrawalRequest.PAYMENT_METHOD_BANK
        else:
            self.fields['payment_method'].choices = [('', 'Select payment method')] + method_choices

        for field in self.fields.values():
            field.widget.attrs.setdefault('class', 'form-control')

    def clean_amount(self):
        amount = self.cleaned_data.get('amount')
        wallet_balance = self.profile.wallet_balance or 0
        if amount and amount > wallet_balance:
            raise forms.ValidationError('Withdrawal amount cannot be greater than your current wallet balance.')
        return amount

    # --- Names: letters only -------------------------------------------------
    def clean_full_name(self):
        return _clean_name_field(self.cleaned_data.get('full_name'), 'Full name')

    def clean_bank_account_name(self):
        return _clean_name_field(self.cleaned_data.get('bank_account_name'), 'Account holder name')

    # --- Account identifiers: digits only ------------------------------------
    def clean_bank_account_number(self):
        # Length varies by bank and country, so only the digits are enforced.
        return _clean_digits_field(self.cleaned_data.get('bank_account_number'), 'Account number')

    def clean_routing_number(self):
        return _clean_digits_field(self.cleaned_data.get('routing_number'), 'Routing number', 9)

    def clean_sort_code(self):
        return _clean_digits_field(self.cleaned_data.get('sort_code'), 'Sort code', 6)

    def clean_nuban_number(self):
        return _clean_digits_field(self.cleaned_data.get('nuban_number'), 'NUBAN account number', 10)

    def clean_transit_number(self):
        return _clean_digits_field(self.cleaned_data.get('transit_number'), 'Transit number', 5)

    def clean_institution_number(self):
        return _clean_digits_field(self.cleaned_data.get('institution_number'), 'Institution number', 3)

    # --- IBAN: general alphanumeric -----------------------------------------
    def clean_iban(self):
        """IBANs are letters and digits only, conventionally written in groups
        of four. Spaces are stripped and the value is upper-cased for storage.
        """
        iban = self.cleaned_data.get('iban')
        if not iban:
            return iban
        cleaned = SEPARATORS_RE.sub('', iban.strip())
        if not ALNUM_RE.fullmatch(cleaned):
            raise forms.ValidationError('IBAN may only contain letters and numbers.')
        cleaned = cleaned.upper()  # after the check: 'ß'.upper() is 'SS', which would sneak past it
        if not (15 <= len(cleaned) <= 34):
            raise forms.ValidationError('IBAN must be between 15 and 34 characters.')
        if not re.match(r'^[A-Z]{2}[0-9]{2}', cleaned):
            raise forms.ValidationError(
                'IBAN must start with a 2-letter country code followed by 2 check digits.'
            )
        return cleaned

    def clean(self):
        cleaned_data = super().clean()
        payment_method = cleaned_data.get('payment_method')

        if self.is_first_withdrawal and payment_method != WalletWithdrawalRequest.PAYMENT_METHOD_BANK:
            self.add_error('payment_method', 'Your first withdrawal must be into a bank account.')

        if payment_method == WalletWithdrawalRequest.PAYMENT_METHOD_CHARITY:
            if not cleaned_data.get('charity'):
                self.add_error('charity', 'Please choose the charity to donate to.')
        else:
            cleaned_data['charity'] = None

        country = cleaned_data.get('country')
        country_code = str(getattr(country, 'code', '') or '').upper()

        if payment_method == WalletWithdrawalRequest.PAYMENT_METHOD_PAYPAL:
            if not cleaned_data.get('paypal_email'):
                self.add_error('paypal_email', 'PayPal email address is required.')

        if payment_method == WalletWithdrawalRequest.PAYMENT_METHOD_BANK:
            if not cleaned_data.get('bank_account_name'):
                self.add_error('bank_account_name', 'Account holder name is required.')
            if not cleaned_data.get('bank_account_number') and country_code not in ('GB', 'NG'):
                self.add_error('bank_account_number', 'Account number is required.')

            if country_code == 'US' and not cleaned_data.get('routing_number'):
                self.add_error('routing_number', 'ABA routing number is required for United States bank transfer.')
            elif country_code == 'GB' and not (cleaned_data.get('sort_code') and cleaned_data.get('bank_account_number')) and not cleaned_data.get('iban'):
                self.add_error('iban', 'Provide either Sort Code with Account Number, or IBAN for United Kingdom transfer.')
            elif country_code == 'NG':
                if not cleaned_data.get('nuban_number'):
                    self.add_error('nuban_number', 'NUBAN account number is required for Nigeria bank transfer.')
                if not cleaned_data.get('bank_name'):
                    self.add_error('bank_name', 'Bank name is required for Nigeria bank transfer.')
            elif country_code == 'CA':
                if not cleaned_data.get('transit_number'):
                    self.add_error('transit_number', 'Transit number is required for Canada EFT transfer.')
                if not cleaned_data.get('institution_number'):
                    self.add_error('institution_number', 'Institution number is required for Canada EFT transfer.')

        if payment_method == WalletWithdrawalRequest.PAYMENT_METHOD_GIFT_CARD:
            if not cleaned_data.get('gift_card_brand'):
                self.add_error('gift_card_brand', 'Gift card brand is required.')
            if not cleaned_data.get('gift_card_email'):
                self.add_error('gift_card_email', 'Gift card delivery email is required.')

        return cleaned_data

    def save(self, commit=True):
        request = super().save(commit=False)
        request.profile = self.profile
        request.currency_code = self.profile.wallet_currency_code
        request.currency_symbol = self.profile.wallet_currency_symbol
        request.set_charity_bonus()          # donation: Sudraw adds 20% (10 -> charity gets 12)
        if commit:
            request.save()
        return request

class BaseAnswerFormSet(BaseFormSet):
    def clean(self):
        """Check that at least one answer is provided for required questions."""
        if any(self.errors):
            return

        for form in self.forms:
            if form.cleaned_data.get('DELETE'):
                continue
            
            question = form.cleaned_data.get('question')
            text_answer = form.cleaned_data.get('text_answer')
            selected_choices = form.cleaned_data.get('selected_choices')
            rating_value = form.cleaned_data.get('rating_value')
            
            if question.is_required:
                if question.question_type == 'text' and not text_answer:
                    raise forms.ValidationError(
                        _('This is a required question. Please provide an answer.')
                    )
                elif question.question_type in ['single_choice', 'multiple_choice'] and not selected_choices:
                    raise forms.ValidationError(
                        _('Please select at least one option for this question.')
                    )
                elif question.question_type == 'rating' and not rating_value:
                    raise forms.ValidationError(
                        _('Please provide a rating for this question.')
                    )


class AnswerForm(forms.ModelForm):
    class Meta:
        model = Answer
        fields = ['question', 'text_answer', 'selected_choices', 'rating_value']
        widgets = {
            'question': forms.HiddenInput(),
            'text_answer': forms.Textarea(attrs={
                'class': 'form-control',
                'rows': 3,
                'placeholder': 'Type your answer here...'
            }),
            'selected_choices': forms.CheckboxSelectMultiple(attrs={
                'class': 'form-check-input'
            }),
            'rating_value': forms.RadioSelect(attrs={
                'class': 'form-check-input'
            }),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['selected_choices'].queryset = self.initial.get('question').choices.all()
        
        # Customize the form based on question type
        question = self.initial.get('question')
        if question:
            if question.question_type == 'text':
                self.fields['text_answer'].required = question.is_required
                self.fields['selected_choices'].widget = forms.HiddenInput()
                self.fields['rating_value'].widget = forms.HiddenInput()
            elif question.question_type == 'single_choice':
                self.fields['selected_choices'].widget = forms.RadioSelect(attrs={'class': 'form-check-input'})
                self.fields['text_answer'].widget = forms.HiddenInput()
                self.fields['rating_value'].widget = forms.HiddenInput()
                self.fields['selected_choices'].required = question.is_required
            elif question.question_type == 'multiple_choice':
                self.fields['selected_choices'].widget = forms.CheckboxSelectMultiple(attrs={'class': 'form-check-input'})
                self.fields['text_answer'].widget = forms.HiddenInput()
                self.fields['rating_value'].widget = forms.HiddenInput()
                self.fields['selected_choices'].required = question.is_required
            elif question.question_type == 'rating':
                self.fields['rating_value'].widget = forms.NumberInput(attrs={
                    'class': 'form-control',
                    'min': 1,
                    'max': 5,
                    'style': 'width: 80px; display: inline-block;'
                })
                self.fields['text_answer'].widget = forms.HiddenInput()
                self.fields['selected_choices'].widget = forms.HiddenInput()
                self.fields['rating_value'].required = question.is_required


class SurveyResponseForm(forms.ModelForm):
    class Meta:
        model = SurveyResponse
        fields = []  # We'll add fields dynamically

    def __init__(self, survey, *args, **kwargs):
        self.survey = survey
        super().__init__(*args, **kwargs)
        
        # In the __init__ method of SurveyResponseForm, add the data-question-type attribute
        for question in survey.questions.all().order_by('order'):
            field_name = f'question_{question.id}'
            if question.question_type == 'text':
                self.fields[field_name] = forms.CharField(
                    widget=forms.Textarea(attrs={
                        'class': 'form-control',
                        'rows': 3,
                        'data_question_type': question.question_type
                    }),
                    required=question.is_required,
                    label=question.question_text
                )
            elif question.question_type == 'single_choice':
                self.fields[field_name] = forms.ModelChoiceField(
                    queryset=question.choices.all(),
                    widget=forms.RadioSelect(attrs={
                        'class': 'form-check-input',
                        'data_question_type': question.question_type
                    }),
                    required=question.is_required,
                    label=question.question_text
                )
            elif question.question_type == 'multiple_choice':
                self.fields[field_name] = forms.ModelMultipleChoiceField(
                    queryset=question.choices.all(),
                    widget=forms.CheckboxSelectMultiple(attrs={
                        'class': 'form-check-input',
                        'data_question_type': question.question_type
                    }),
                    required=question.is_required,
                    label=question.question_text
                )
            elif question.question_type == 'rating':
                self.fields[field_name] = forms.IntegerField(
                    widget=forms.NumberInput(attrs={
                        'class': 'form-range',
                        'type': 'range',
                        'min': 1,
                        'max': 5,
                        'data_question_type': question.question_type
                    }),
                    required=question.is_required,
                    label=question.question_text
                )
            
            # Store the question object in the field for template access
            self.fields[field_name].question = question


class UserRegistrationForm(UserCreationForm):
    """Custom user registration form that includes user type and name fields."""
    email = forms.EmailField(
        required=True,
        widget=forms.EmailInput(attrs={'class': 'form-control', 'placeholder': 'Enter your email'})
    )
    first_name = forms.CharField(
        max_length=30,
        required=True,
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'First name'})
    )
    last_name = forms.CharField(
        max_length=30,
        required=True,
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Last name'})
    )
    user_type = forms.ChoiceField(
        choices=UserProfile.USER_TYPE_CHOICES,
        initial='frontend',
        widget=forms.HiddenInput(),  # Hidden since we're setting it to 'frontend' for web users
        required=False
    )
    
    class Meta:
        model = User
        fields = ('username', 'email', 'first_name', 'last_name', 'password1', 'password2', 'user_type')
        widgets = {
            'username': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Choose a username'}),
        }
    
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Set up password fields with Bootstrap classes
        self.fields['password1'].widget.attrs.update({'class': 'form-control', 'placeholder': 'Create a password'})
        self.fields['password2'].widget.attrs.update({'class': 'form-control', 'placeholder': 'Confirm password'})
        # Set user_type to 'frontend' by default for web signups
        self.initial['user_type'] = 'frontend'
    
    def save(self, commit=True):
        user = super().save(commit=False)
        user.email = self.cleaned_data['email']
        user.first_name = self.cleaned_data['first_name']
        user.last_name = self.cleaned_data['last_name']
        if commit:
            user.save()
            # Create user profile with the selected user type
            UserProfile.objects.create(
                user=user,
                user_type=self.cleaned_data.get('user_type', 'frontend')
            )
        return user

    def clean(self):
        cleaned_data = super().clean()
        
        # Add any custom validation here if needed
        
        return cleaned_data

class UserRegisterForm(forms.ModelForm):
    email = forms.EmailField(required=True)
    first_name = forms.CharField(max_length=30, required=True)
    middle_name = forms.CharField(max_length=100, required=False)
    last_name = forms.CharField(max_length=30, required=True)
    # Location fields
    # City, state, and country are now mandatory for registration per requirement.
    city = forms.CharField(max_length=100, required=True)
    state = forms.CharField(max_length=100, required=True)
    country = forms.ModelChoiceField(
        queryset=Country.objects.none(),  # Will be set in __init__
        required=True,
        label="Country",
        empty_label="Select Country"
    )
    year_of_birth = forms.IntegerField(
        required=False,
        min_value=1900,
        max_value=timezone.now().year - 18,  # Minimum age 18
        widget=forms.NumberInput(attrs={'placeholder': 'Year of birth (e.g., 1990)'})
    )
    profile_picture = forms.ImageField(required=False)
    
    class Meta:
        model = User
        fields = ['email', 'first_name', 'middle_name', 'last_name',
                 'city', 'state', 'country', 'year_of_birth', 'profile_picture']
    def __init__(self, *args, **kwargs):
        country_queryset = kwargs.pop('country_queryset', None)
        super().__init__(*args, **kwargs)
        
        if country_queryset is not None:
            self.fields['country'].queryset = country_queryset
        else:
            self.fields['country'].queryset = Country.objects.all()
        
        # Set email as username field
        self.fields['email'].label = "Email/Username"
        self.fields['email'].help_text = "This will be used as your username for login"

    def clean_email(self):
        email = self.cleaned_data.get('email')
        # Check if email already exists in User model
        if User.objects.filter(email=email).exists():
            raise forms.ValidationError("A user with that email already exists.")
        # Check if username (email) already exists
        if User.objects.filter(username=email).exists():
            raise forms.ValidationError("A user with that username already exists.")
        return email

    def clean_year_of_birth(self):
        year_of_birth = self.cleaned_data.get('year_of_birth')
        if year_of_birth:
            current_year = timezone.now().year
            max_year = current_year - 18  # Minimum age 18

            if year_of_birth > max_year:
                raise forms.ValidationError(
                    f'You must be at least 18 years old to register. Maximum year allowed is {max_year}.'
                )
            
            if year_of_birth < 1900:
                raise forms.ValidationError('Year of birth cannot be before 1900.')
        
        return year_of_birth

    def save(self, commit=True):
        print(f'Form cleaned data: {self.cleaned_data}')
        # Create user with email as username and no password
        user = super().save(commit=False)
        user.username = self.cleaned_data['email']  # Use email as username
        user.email = self.cleaned_data['email']
        user.first_name = self.cleaned_data['first_name']
        user.last_name = self.cleaned_data['last_name']
        # Set a random password that won't be used (Django requires it)
        user.set_password(User.objects.make_random_password())
        
        if commit:
            user.save()
            # Create or update user profile
            profile, created = UserProfile.objects.get_or_create(user=user)
            profile.middle_name = self.cleaned_data.get('middle_name', '')
            profile.city = self.cleaned_data.get('city', '')
            profile.state = self.cleaned_data.get('state', '')
            profile.country = self.cleaned_data.get('country')
            
            # Convert year_of_birth to date_of_birth if provided
            year_of_birth = self.cleaned_data.get('year_of_birth')
            if year_of_birth:
                from datetime import date
                profile.date_of_birth = date(year_of_birth, 1, 1)  # Default to January 1st
                
            if self.cleaned_data.get('profile_picture'):
                profile.profile_picture = self.cleaned_data['profile_picture']
            profile.user_type = 'frontend'
            profile.save()
        return user
        
class EditProfileForm(forms.ModelForm):
    class Meta:
        model = UserProfile
        fields = ('phone_number', 'bio', 'profile_picture', 'address', 'date_of_birth')
        widgets = {
            'bio': forms.Textarea(attrs={'rows': 3}),
            'date_of_birth': forms.DateInput(attrs={'type': 'date'}),
            'address': forms.Textarea(attrs={'rows': 2}),
        }
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Add user fields to the form
        user = self.instance.user
        self.fields['first_name'] = forms.CharField(initial=user.first_name, max_length=30, required=False, disabled=True)
        self.fields['last_name'] = forms.CharField(initial=user.last_name, max_length=150, required=False, disabled=True)
        self.fields['email'] = forms.EmailField(initial=user.email, required=True, disabled=True)
    def clean_profile_picture(self):
        picture = self.cleaned_data.get('profile_picture')
        if picture:
            try:
                # Validate image size (max 2MB)
                if picture.size > 2 * 1024 * 1024:
                    raise forms.ValidationError("Image file too large (max 2MB)")
                
                # Validate image dimensions
                w, h = get_image_dimensions(picture)
                if w > 1000 or h > 1000:
                    raise forms.ValidationError("Image dimensions too large (max 1000x1000px)")
                    
            except AttributeError:
                # Handles case when we get an image that was not uploaded
                pass
                
        return picture
    def save(self, commit=True):
        profile = super().save(commit=False)
        if commit:
            profile.save()
        return profile

class SurveyResponseForm(forms.Form):
    OTHER_CHOICE_VALUE = '__other__'
    OTHER_LABEL = 'Other (please specify)'

    def __init__(self, *args, **kwargs):
        self.survey = kwargs.pop('survey', None)
        self.question_id = kwargs.pop('question_id', None)
        super().__init__(*args, **kwargs)
        
        if self.survey and self.question_id:
            try:
                question = self.survey.questions.get(id=self.question_id)
                self.add_question_field(question)
            except Question.DoesNotExist:
                pass

    def add_question_field(self, question):
        field_name = f'question_{question.id}'
        help_text = getattr(question, 'help_text', '') or ''
        options = list(question.choices.all())

        if any(c.is_disqualifying for c in options):
            # Screening Gate (it has untruthful options), whatever type it was saved as:
            # pick ONE option, or type an answer that isn't listed in the box below.
            self.fields[field_name] = forms.ChoiceField(
                label=question.question_text,
                required=False,                       # an option OR typed text (see clean)
                choices=[(str(c.id), c.choice_text) for c in options],
                widget=forms.RadioSelect(attrs={'class': 'form-check-input'}),
                help_text=help_text,
            )
            self.fields[field_name].question = question
            self.fields[field_name].screening = True
            self.add_not_listed_field(question, field_name)
            return

        if question.question_type == 'text':
            self.fields[field_name] = forms.CharField(
                label=question.question_text,
                required=question.is_required,
                widget=forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
                help_text=help_text
            )
        elif question.question_type == 'single_choice':
            options = list(question.choices.all())
            screening = any(c.is_disqualifying for c in options)
            # Every question offers "Other"; a screening question only when its
            # document gives a "not listed - type yours" (green) line.
            # Screening questions get a type-your-own box instead (see add_not_listed_field).
            allow_other = not screening
            choices = [(str(c.id), c.choice_text) for c in options]
            if allow_other:
                choices.append((self.OTHER_CHOICE_VALUE, self.other_choice_label(question, screening)))
            self.fields[field_name] = forms.ChoiceField(
                label=question.question_text,
                required=question.is_required,
                choices=choices,
                widget=forms.RadioSelect(attrs={'class': 'form-check-input'}),
                help_text=help_text
            )
            if allow_other:
                self.add_other_text_field(question, field_name)
        elif question.question_type == 'multiple_choice':
            options = list(question.choices.all())
            screening = any(c.is_disqualifying for c in options)
            # Every question offers "Other (please specify)", except screening questions,
            # which get an always-visible type-your-own box instead (add_not_listed_field).
            allow_other = not screening
            choices = [(str(c.id), c.choice_text) for c in options]
            if allow_other:
                choices.append((self.OTHER_CHOICE_VALUE, self.OTHER_LABEL))
            self.fields[field_name] = forms.MultipleChoiceField(
                label=question.question_text,
                # With a type-your-own box, ticking nothing is fine if something is typed (see clean).
                required=question.is_required and not screening,
                choices=choices,
                widget=forms.CheckboxSelectMultiple(attrs={'class': 'form-check-input'}),
                help_text=help_text
            )
            if allow_other:
                self.add_other_text_field(question, field_name)
            else:
                # Screening question: always offer the type-your-own box (green line in the documents).
                self.add_not_listed_field(question, field_name)
        elif question.question_type == 'rating':
            self.fields[field_name] = forms.IntegerField(
                label=question.question_text,
                required=question.is_required,
                min_value=1,
                max_value=5,
                widget=forms.NumberInput(attrs={'class': 'form-control', 'type': 'range', 'min': '1', 'max': '5'}),
                help_text=help_text
            )

        if field_name in self.fields:
            self.fields[field_name].question = question

    def other_choice_label(self, question, screening):
        return self.OTHER_LABEL

    def add_not_listed_field(self, question, choice_field_name):
        """Screening question: an always-visible box to type an answer that isn't listed."""
        label = question.not_listed_label
        if not label and self.survey is not None and self.survey.category_id:
            from .survey_import import not_listed_label    # from the category name, e.g. "restaurant"
            label = not_listed_label(self.survey.category.name)
        label = label or 'brand'                           # generic when nothing else fits
        field = forms.CharField(
            label=f'Not listed? Type the name of the {label} you use',
            required=False,
            max_length=500,
            widget=forms.TextInput(attrs={
                'class': 'form-control not-listed-input',
                'placeholder': f'e.g. your local {label}',
                'autocomplete': 'off',
            }),
        )
        field.question = question
        field.not_listed = True
        self.fields[f'{choice_field_name}_other'] = field

    def add_other_text_field(self, question, choice_field_name):
        other_field_name = f'{choice_field_name}_other'
        label, placeholder = 'Please specify', 'Please specify'
        self.fields[other_field_name] = forms.CharField(
            label=label,
            required=False,
            max_length=500,
            widget=forms.TextInput(attrs={
                'class': 'form-control other-answer-input',
                'placeholder': placeholder,
                'data_other_for': choice_field_name,
                'data-other-for': choice_field_name,
                'data_question_type': 'other_text',
            })
        )
        self.fields[other_field_name].question = question

    def clean(self):
        cleaned_data = super().clean()

        for field_name, field in self.fields.items():
            question = getattr(field, 'question', None)
            screening = getattr(field, 'screening', False)
            if not question or (question.question_type not in ['single_choice', 'multiple_choice'] and not screening):
                continue
            if field_name.endswith('_other'):
                continue

            answer_value = cleaned_data.get(field_name)
            other_text = (cleaned_data.get(f'{field_name}_other') or '').strip()
            other_selected = False

            if screening:
                other_selected = False
            elif question.question_type == 'multiple_choice':
                other_selected = self.OTHER_CHOICE_VALUE in (answer_value or [])
            else:
                other_selected = answer_value == self.OTHER_CHOICE_VALUE

            if other_selected and not other_text:
                self.add_error(f'{field_name}_other', 'Please type your "Other" answer.')

            # Screening Gate: choose one option, or type yours - one answer, not both.
            other_field = self.fields.get(f'{field_name}_other')
            if getattr(other_field, 'not_listed', False) and field_name not in self.errors:
                if answer_value and other_text:
                    self.add_error(field_name, 'Please choose one option or type yours in the box - not both.')
                elif question.is_required and not answer_value and not other_text:
                    self.add_error(field_name, 'Please choose one option, or type yours in the box below.')

        return cleaned_data

    def save(self, user, survey, commit=True):
        """Save the survey response and answers"""
        if not self.is_valid():
            raise ValueError("Cannot save invalid form")
            
        # Get or create the survey response
        survey_response, created = SurveyResponse.objects.get_or_create(
            user=user,
            survey=survey,
            defaults={'completed_at': timezone.now()}
        )
        
        # Get the current question
        question = Question.objects.get(id=self.question_id)
        
        # Save the answer
        field_name = f'question_{question.id}'
        answer_value = self.cleaned_data.get(field_name)
        other_text = (self.cleaned_data.get(f'{field_name}_other') or '').strip()
        
        if answer_value or other_text:  # Only save if there's an answer
            # Delete any existing answer for this question
            Answer.objects.filter(
                response=survey_response,
                question=question
            ).delete()
            
            # Create new answer
            answer = Answer(
                response=survey_response,
                question=question
            )
            
            # Save the answer first to get an ID
            answer.save()
            
            # Now handle the answer value based on question type
            if question.question_type in ['multiple_choice', 'single_choice']:
                # For choice-based questions, set the selected choices
                if isinstance(answer_value, (list, tuple)):
                    selected_choice_ids = [value for value in answer_value if value != self.OTHER_CHOICE_VALUE]
                    answer.selected_choices.set(selected_choice_ids)
                else:
                    selected_choice_ids = [] if answer_value == self.OTHER_CHOICE_VALUE else [answer_value]
                    answer.selected_choices.set(selected_choice_ids)
                if other_text:
                    answer.text_answer = other_text
                    answer.save(update_fields=['text_answer'])
            elif question.question_type == 'text':
                # For text answers
                answer.text_answer = str(answer_value)
                answer.save()
            elif question.question_type == 'rating':
                # For rating questions
                answer.rating_value = int(answer_value)
                answer.save()
        
        return survey_response


class PollResponseForm(forms.Form):
    def __init__(self, *args, **kwargs):
        self.poll = kwargs.pop('poll', None)
        self.question_id = kwargs.pop('question_id', None)
        super().__init__(*args, **kwargs)

        if self.poll and self.question_id:
            try:
                question = self.poll.questions.get(id=self.question_id)
                self.add_question_field(question)
            except self.poll.questions.model.DoesNotExist:
                pass
        elif self.poll:
            for question in self.poll.questions.all().order_by('order', 'id'):
                self.add_question_field(question)

    def add_question_field(self, question):
        field_name = f'poll_question_{question.id}'

        if question.question_type == 'text':
            self.fields[field_name] = forms.CharField(
                label=question.question_text,
                required=question.is_required,
                widget=forms.Textarea(attrs={
                    'class': 'form-control',
                    'rows': 3,
                    'placeholder': 'Type your answer here...',
                    'data_question_type': question.question_type
                })
            )
        elif question.question_type == 'multiple_choice':
            self.fields[field_name] = forms.ModelMultipleChoiceField(
                label=question.question_text,
                required=question.is_required,
                queryset=question.choices.all(),
                widget=forms.CheckboxSelectMultiple(attrs={
                    'class': 'form-check-input',
                    'data_question_type': question.question_type
                })
            )
        elif question.question_type == 'single_choice':
            self.fields[field_name] = forms.ModelChoiceField(
                label=question.question_text,
                required=question.is_required,
                queryset=question.choices.all(),
                widget=forms.RadioSelect(attrs={
                    'class': 'form-check-input',
                    'data_question_type': question.question_type
                })
            )
        elif question.question_type == 'rating':
            self.fields[field_name] = forms.IntegerField(
                label=question.question_text,
                required=question.is_required,
                min_value=1,
                max_value=5,
                initial=3,
                widget=forms.NumberInput(attrs={
                    'class': 'form-range',
                    'type': 'range',
                    'min': '1',
                    'max': '5',
                    'data_question_type': question.question_type
                })
            )

        self.fields[field_name].question = question

    def save(self, user, poll):
        if not self.is_valid():
            raise ValueError("Cannot save invalid poll form")

        response = PollResponse.objects.create(user=user, poll=poll)

        for question in poll.questions.all().order_by('order', 'id'):
            field_name = f'poll_question_{question.id}'
            answer_value = self.cleaned_data.get(field_name)

            if not answer_value and not question.is_required:
                continue

            answer = PollAnswer.objects.create(
                response=response,
                question=question,
                text_answer=str(answer_value) if question.question_type == 'text' else None,
                rating_value=int(answer_value) if question.question_type == 'rating' and answer_value else None
            )

            if question.question_type == 'multiple_choice' and answer_value:
                answer.selected_choices.set(answer_value)
            elif question.question_type == 'single_choice' and answer_value:
                answer.selected_choices.set([answer_value])

        return response
