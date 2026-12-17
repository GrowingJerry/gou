"""AI 能力网关 - DRF 序列化器。"""
from rest_framework import serializers

from apps.core.ai_service.models import AIGenerationTask, AIProviderConfig


class AIGenerationTaskSerializer(serializers.ModelSerializer):
    """任务序列化器（输出）。"""
    project_name = serializers.CharField(source='project.name', read_only=True)
    user_name = serializers.CharField(source='user.username', read_only=True)

    class Meta:
        model = AIGenerationTask
        fields = [
            'id', 'project', 'project_name',
            'user', 'user_name',
            'task_type', 'provider', 'model_name',
            'status', 'input_payload', 'output_script', 'output_json', 'error',
            'created_at', 'started_at', 'finished_at',
        ]
        read_only_fields = [
            'id', 'project', 'user', 'task_type', 'provider', 'model_name',
            'status', 'output_script', 'output_json', 'error',
            'created_at', 'started_at', 'finished_at',
        ]


class AIProviderConfigSerializer(serializers.ModelSerializer):
    """Provider 配置序列化器。"""

    class Meta:
        model = AIProviderConfig
        fields = ['current_provider', 'model', 'base_url', 'extra', 'updated_at']
        read_only_fields = ['updated_at']


class SubmitTaskSerializer(serializers.Serializer):
    """提交任务的入参序列化器。"""
    project_id = serializers.IntegerField(required=True)
    input_payload = serializers.JSONField(required=True)
    task_type = serializers.ChoiceField(
        choices=['record_to_script', 'intent_to_steps'], default='record_to_script')
    provider_name = serializers.CharField(required=False, allow_blank=True)

    def validate_input_payload(self, value):
        if not isinstance(value, dict):
            raise serializers.ValidationError('input_payload 必须是对象')
        return value

    def validate(self, attrs):
        payload = attrs['input_payload']
        if attrs.get('task_type', 'record_to_script') == 'record_to_script':
            if 'steps' not in payload:
                raise serializers.ValidationError(
                    {'input_payload': 'input_payload 必须包含 steps 字段'})
            if not isinstance(payload['steps'], list):
                raise serializers.ValidationError(
                    {'input_payload': 'steps 必须是数组'})
        return attrs


class SwitchProviderSerializer(serializers.Serializer):
    """切换 Provider 的入参序列化器。"""
    current_provider = serializers.CharField(required=True)
    model = serializers.CharField(required=False, allow_blank=True, default='')
    base_url = serializers.CharField(required=False, allow_blank=True, default='')
    extra = serializers.JSONField(required=False, default=dict)
