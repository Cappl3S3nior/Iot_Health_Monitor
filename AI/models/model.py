"""CNN một kênh và nhánh đối kháng chỉ dùng cho AFib khi train."""

import torch
from torch import nn


class GradientReversal(torch.autograd.Function):
    @staticmethod
    def forward(ctx, features, strength):
        ctx.strength = strength
        return features.view_as(features)

    @staticmethod
    def backward(ctx, grad):
        # Đổi hướng cập nhật encoder, không đảo gradient của chính domain head.
        return -ctx.strength * grad, None


def block(inputs, outputs, kernel, stride=1, dilation=1):
    return nn.Sequential(
        nn.Conv1d(inputs, outputs, kernel, stride=stride, dilation=dilation,
                  padding=dilation * (kernel // 2), bias=False),
        nn.BatchNorm1d(outputs),
        nn.ReLU(),
    )


class ECGClassifier(nn.Module):
    """Đầu vào (batch, 2500, 1) đã Z-score. Đầu ra là logits N, AFib, Premature."""

    def __init__(self):
        super().__init__()
        self.encoder = nn.Sequential(
            block(1, 12, 15, stride=3), nn.MaxPool1d(2),
            block(12, 20, 9), nn.MaxPool1d(2),
            block(20, 32, 7), nn.MaxPool1d(2),
            block(32, 40, 5), nn.MaxPool1d(2),
            block(40, 48, 5), block(48, 48, 5, dilation=2),
        )
        self.project = nn.Sequential(nn.Linear(96, 64), nn.ReLU())
        self.classifier = nn.Sequential(nn.Dropout(.2), nn.Linear(64, 3))

    def features(self, x):
        if x.ndim != 3 or x.shape[1:] != (2500, 1):
            raise ValueError("Expected (batch, 2500, 1)")
        h = self.encoder(x.transpose(1, 2))
        # Giữ cả thông tin trung bình lẫn đáp ứng mạnh của nhịp hiếm.
        return self.project(torch.cat([h.mean(-1), h.amax(-1)], dim=1))

    def forward(self, x):
        return self.classifier(self.features(x))


class DomainClassifier(nn.Module):
    """Chỉ gọi với feature của các cửa sổ có nhãn thật là AFib."""

    def __init__(self):
        super().__init__()
        self.head = nn.Sequential(nn.Linear(64, 32), nn.ReLU(), nn.Linear(32, 2))

    def forward(self, features, strength):
        return self.head(GradientReversal.apply(features, strength))
