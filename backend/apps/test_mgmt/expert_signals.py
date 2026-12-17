from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver


@receiver(post_save, sender='test_mgmt.KnowledgeArticle')
@receiver(post_save, sender='test_mgmt.PmState')
@receiver(post_save, sender='test_mgmt.PmCommand')
def source_written(sender, instance, raw=False, **kwargs):
    if not raw:
        from .expert_service import refresh_source_impacts

        kind = 'article' if sender._meta.model_name == 'knowledgearticle' else 'pm_document'
        refresh_source_impacts(instance.project_id, kind, str(instance.pk) if kind == 'article' else None)


@receiver(post_delete, sender='test_mgmt.KnowledgeArticle')
def article_deleted(sender, instance, origin=None, **kwargs):
    if isinstance(origin, sender) or getattr(origin, 'model', None) is sender:
        from .expert_service import refresh_source_impacts

        refresh_source_impacts(instance.project_id, 'article', str(instance.pk))


@receiver(post_save, sender='test_mgmt.FactoryRecipe')
def recipe_written(sender, instance, created=False, raw=False, **kwargs):
    if not (created or raw):
        from .expert_assets import recipe_version
        from .expert_service import refresh_recipe_impacts

        stored = sender.objects.get(pk=instance.pk)
        refresh_recipe_impacts(stored.project_id, stored.pk, recipe_version(stored))


@receiver(post_delete, sender='test_mgmt.FactoryRecipe')
def recipe_deleted(sender, instance, origin=None, **kwargs):
    if isinstance(origin, sender) or getattr(origin, 'model', None) is sender:
        from .expert_service import refresh_recipe_impacts

        refresh_recipe_impacts(instance.project_id, instance.pk, '')
