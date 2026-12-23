import re

from django import forms
from django.utils import timezone
from django.utils.text import slugify

from .models import BlogPost, BlogSection, SupportRequest

TEXTAREA_ATTRS = {
    "class": "field support-textarea",
    "rows": 6,
    "placeholder": "What can we help with?",
}

BLOG_FIELD_ATTRS = {
    "class": "field blog-input",
}

# Root /<slug>/ posts must not collide with app or marketing paths.
BLOG_RESERVED_SLUGS = frozenset(
    {
        "admin",
        "albums",
        "api",
        "blog",
        "celebrants",
        "crm",
        "estate-agents",
        "healthz",
        "kpi",
        "library",
        "llms",
        "login",
        "logout",
        "mcp",
        "notes",
        "oauth",
        "privacy",
        "robots",
        "roll",
        "settings",
        "signup",
        "sitemap",
        "static",
        "support",
        "t",
        "terms",
        # Path suffixes used under /<section>/<slug>/…
        "edit",
        "delete",
    }
)


class SupportRequestForm(forms.ModelForm):
    email = forms.EmailField(
        widget=forms.EmailInput(
            attrs={"class": "field", "placeholder": "Email", "autocomplete": "email"},
        ),
    )
    topic = forms.ChoiceField(
        choices=SupportRequest.Topic.choices,
        widget=forms.Select(attrs={"class": "field"}),
    )
    message = forms.CharField(
        widget=forms.Textarea(attrs=TEXTAREA_ATTRS),
    )

    class Meta:
        model = SupportRequest
        fields = ("email", "topic", "message")


NEW_SECTION_CHOICE = "__new__"


def blog_section_choices():
    """(slug, name) choices for the post form, including main Blog and New section…"""
    rows = list(BlogSection.objects.order_by("name").values_list("slug", "name"))
    return [("", "Blog"), *rows, (NEW_SECTION_CHOICE, "New section…")]


def reserved_root_slugs():
    """Slugs that cannot be used for a root blog post or a new section."""
    return BLOG_RESERVED_SLUGS | set(
        BlogSection.objects.values_list("slug", flat=True)
    )


class BlogSectionForm(forms.ModelForm):
    class Meta:
        model = BlogSection
        fields = ("name", "slug", "lede", "meta_description", "llms_description")
        labels = {
            "name": "Name",
            "slug": "URL slug",
            "lede": "Intro",
            "meta_description": "Meta description",
            "llms_description": "llms.txt blurb",
        }
        widgets = {
            "name": forms.TextInput(
                attrs={**BLOG_FIELD_ATTRS, "placeholder": "Celebrants"}
            ),
            "slug": forms.TextInput(
                attrs={
                    **BLOG_FIELD_ATTRS,
                    "placeholder": "celebrants (auto from name if blank)",
                    "spellcheck": "false",
                }
            ),
            "lede": forms.Textarea(
                attrs={
                    **BLOG_FIELD_ATTRS,
                    "placeholder": "Short intro under the section title",
                    "rows": 2,
                }
            ),
            "meta_description": forms.Textarea(
                attrs={
                    **BLOG_FIELD_ATTRS,
                    "placeholder": (
                        "Meta / OG / Twitter description — about 150 characters, max 155"
                    ),
                    "rows": 3,
                    "maxlength": "155",
                }
            ),
            "llms_description": forms.TextInput(
                attrs={
                    **BLOG_FIELD_ATTRS,
                    "placeholder": "One line for llms.txt (defaults to intro)",
                }
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["slug"].required = False
        self.fields["lede"].required = False
        self.fields["meta_description"].required = False
        self.fields["llms_description"].required = False

    def clean_name(self):
        name = (self.cleaned_data.get("name") or "").strip()
        if not name:
            raise forms.ValidationError("Add a name.")
        return name

    def clean_lede(self):
        return (self.cleaned_data.get("lede") or "").strip()

    def clean_meta_description(self):
        return (self.cleaned_data.get("meta_description") or "").strip()

    def clean_llms_description(self):
        return (self.cleaned_data.get("llms_description") or "").strip()

    def clean_slug(self):
        slug = (self.cleaned_data.get("slug") or "").strip().lower()
        if not slug:
            name = self.data.get("name", "")
            slug = slugify(name)[:32]
        slug = re.sub(r"[^a-z0-9_-]+", "-", slug).strip("-")[:32]
        if not slug:
            raise forms.ValidationError("Add a slug, or a name to derive one.")
        reserved = set(BLOG_RESERVED_SLUGS)
        if self.instance.pk:
            reserved.discard(self.instance.slug)
        else:
            reserved |= set(BlogSection.objects.values_list("slug", flat=True))
        if slug in reserved:
            raise forms.ValidationError("That URL is reserved. Choose another slug.")
        if BlogPost.objects.filter(slug=slug, section=BlogPost.BLOG_SECTION).exists():
            raise forms.ValidationError(
                "A main blog post already uses that slug. Choose another."
            )
        qs = BlogSection.objects.filter(slug=slug)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise forms.ValidationError("That section slug is already in use.")
        return slug


class BlogPostForm(forms.ModelForm):
    class Meta:
        model = BlogPost
        fields = (
            "title",
            "heading",
            "byline",
            "slug",
            "section",
            "excerpt",
            "meta_description",
            "seo_notes",
            "body",
            "is_published",
        )
        labels = {
            "is_published": "Published",
            "meta_description": "Meta description",
            "seo_notes": "SEO notes (private)",
            "heading": "H1",
            "byline": "Byline",
            "section": "Section",
            "excerpt": "Index excerpt",
        }
        widgets = {
            "title": forms.TextInput(
                attrs={**BLOG_FIELD_ATTRS, "placeholder": "Title for tab and social share"}
            ),
            "heading": forms.TextInput(
                attrs={
                    **BLOG_FIELD_ATTRS,
                    "placeholder": "H1 on the page (defaults to title)",
                }
            ),
            "byline": forms.TextInput(
                attrs={**BLOG_FIELD_ATTRS, "placeholder": "Ramble (leave blank)"}
            ),
            "slug": forms.TextInput(
                attrs={
                    **BLOG_FIELD_ATTRS,
                    "placeholder": "your-post-title (auto from title if blank)",
                    "spellcheck": "false",
                }
            ),
            "section": forms.Select(
                attrs={**BLOG_FIELD_ATTRS, "data-section-select": "1"}
            ),
            "excerpt": forms.Textarea(
                attrs={
                    **BLOG_FIELD_ATTRS,
                    "placeholder": "Short summary for the index listing",
                    "rows": 2,
                }
            ),
            "meta_description": forms.Textarea(
                attrs={
                    **BLOG_FIELD_ATTRS,
                    "placeholder": (
                        "Meta / OG / Twitter description — about 150 characters, max 155"
                    ),
                    "rows": 3,
                    "maxlength": "155",
                }
            ),
            "seo_notes": forms.Textarea(
                attrs={
                    **BLOG_FIELD_ATTRS,
                    "placeholder": (
                        "Private: target phrases, autocomplete checks, research notes"
                    ),
                    "rows": 4,
                }
            ),
            "body": forms.Textarea(
                attrs={
                    **BLOG_FIELD_ATTRS,
                    "placeholder": (
                        "Write the post. Separate paragraphs with a blank line.\n"
                        "## Subheading (or ### for a smaller one)\n"
                        "- Bullet points, or 1. 2. 3. for numbered lists\n"
                        "Q: A question readers ask\n"
                        "A: The direct answer.\n"
                        "**Bold** text, and links: [Ramble](https://yourramble.com) or paste a URL."
                    ),
                    "rows": 18,
                }
            ),
            "is_published": forms.CheckboxInput(attrs={"class": "blog-checkbox"}),
        }

    new_section_name = forms.CharField(
        required=False,
        label="New section name",
        widget=forms.TextInput(
            attrs={
                **BLOG_FIELD_ATTRS,
                "placeholder": "e.g. Estate agents",
                "data-new-section-name": "1",
            }
        ),
        help_text="Only needed when Section is “New section…”. Creates /your-slug/.",
    )

    def __init__(self, *args, as_draft=False, **kwargs):
        """``as_draft`` saves the post unpublished and lets the body be empty."""
        super().__init__(*args, **kwargs)
        self.as_draft = as_draft
        self._pending_section = None
        self.fields["slug"].required = False
        self.fields["heading"].required = False
        self.fields["excerpt"].required = False
        self.fields["meta_description"].required = False
        self.fields["seo_notes"].required = False
        self.fields["is_published"].required = False
        self.fields["section"].required = False
        self.fields["section"].choices = blog_section_choices()
        self.fields["new_section_name"].required = False
        if as_draft:
            self.fields["body"].required = False
        self.order_fields(
            [
                "title",
                "heading",
                "byline",
                "slug",
                "section",
                "new_section_name",
                "excerpt",
                "meta_description",
                "seo_notes",
                "body",
                "is_published",
            ]
        )

    def clean_title(self):
        title = (self.cleaned_data.get("title") or "").strip()
        if not title:
            raise forms.ValidationError("Add a title.")
        return title

    def clean_heading(self):
        return (self.cleaned_data.get("heading") or "").strip()

    def clean_byline(self):
        return (self.cleaned_data.get("byline") or "").strip()

    def clean_excerpt(self):
        return (self.cleaned_data.get("excerpt") or "").strip()

    def clean_meta_description(self):
        return (self.cleaned_data.get("meta_description") or "").strip()

    def clean_seo_notes(self):
        return (self.cleaned_data.get("seo_notes") or "").strip()

    def clean_body(self):
        body = (self.cleaned_data.get("body") or "").strip()
        if not body and not self.as_draft:
            raise forms.ValidationError("Add some body text.")
        return body

    def clean_is_published(self):
        if self.as_draft:
            return False
        return bool(self.cleaned_data.get("is_published"))

    def clean_new_section_name(self):
        return (self.cleaned_data.get("new_section_name") or "").strip()

    def clean_section(self):
        section = (self.cleaned_data.get("section") or "").strip()
        if not section:
            return BlogPost.BLOG_SECTION
        if section == NEW_SECTION_CHOICE:
            return NEW_SECTION_CHOICE
        if not BlogSection.objects.filter(slug=section).exists():
            raise forms.ValidationError("Choose a valid section.")
        return section

    def clean(self):
        cleaned = super().clean()
        section = cleaned.get("section")
        if section != NEW_SECTION_CHOICE:
            return cleaned

        name = cleaned.get("new_section_name") or ""
        if not name:
            self.add_error("new_section_name", "Add a name for the new section.")
            return cleaned

        slug = slugify(name)[:32]
        slug = re.sub(r"[^a-z0-9_-]+", "-", slug).strip("-")[:32]
        if not slug:
            self.add_error(
                "new_section_name",
                "Use letters or numbers so we can make a URL slug.",
            )
            return cleaned

        reserved = set(BLOG_RESERVED_SLUGS) | set(
            BlogSection.objects.values_list("slug", flat=True)
        )
        if self.instance and self.instance.pk and self.instance.section:
            reserved.discard(self.instance.section)
        if slug in reserved or BlogPost.objects.filter(
            slug=slug, section=BlogPost.BLOG_SECTION
        ).exists():
            self.add_error(
                "new_section_name",
                "That section URL is already taken or reserved. Choose another name.",
            )
            return cleaned

        self._pending_section = {"name": name, "slug": slug}
        cleaned["section"] = slug
        return cleaned

    def clean_slug(self):
        slug = (self.cleaned_data.get("slug") or "").strip().lower()
        if not slug:
            title = self.data.get("title", "")
            slug = slugify(title)[:220]
        slug = re.sub(r"[^a-z0-9_-]+", "-", slug).strip("-")[:220]
        if not slug:
            raise forms.ValidationError("Add a slug, or a title to derive one.")
        section = (self.data.get("section") or "").strip()
        if section == NEW_SECTION_CHOICE:
            # New section slug is validated in clean(); root reserved check does not apply.
            section = "pending"
        # Root posts must not collide with app paths or section indexes.
        if not section and slug in reserved_root_slugs():
            raise forms.ValidationError("That URL is reserved. Choose another slug.")
        if slug in BLOG_RESERVED_SLUGS:
            raise forms.ValidationError("That URL is reserved. Choose another slug.")
        qs = BlogPost.objects.filter(slug=slug)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise forms.ValidationError("That slug is already in use.")
        return slug

    def save(self, commit=True):
        pending = self._pending_section
        if pending and not BlogSection.objects.filter(slug=pending["slug"]).exists():
            BlogSection.objects.create(
                name=pending["name"],
                slug=pending["slug"],
                lede="",
                meta_description="",
                llms_description="",
            )
        post = super().save(commit=False)
        if post.is_published and post.published_at is None:
            post.published_at = timezone.now()
        if commit:
            post.save()
        return post
